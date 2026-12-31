"""MO2 Virtual File System control.

This module manages the MO2 portable instance: modlist.txt
manipulation, tool execution (LOOT CLI, SSEEdit) via the
``ModOrganizer.exe`` proxy, and profile management.

TASK-011 enhancements:
- All subprocess invocations are fully async with ``asyncio.wait_for`` timeout.
- Zombie process prevention: ``proc.kill()`` + ``proc.wait()`` on timeout.
- Blocking ``psutil`` calls wrapped in ``asyncio.to_thread``.
- WSL2 conditional path translation via :func:`translate_path_if_wsl`.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import datetime
import logging
import os
import pathlib
import stat
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

import aiofiles
import psutil

from sky_claw.sin_consola import creationflags_sin_consola

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Coroutine, Iterator

    from sky_claw.app.security.path_validator import PathValidator

from sky_claw.app.security.links import iter_archivos_propios, link_kind_or_raise_with_retry, rmtree_link_aware
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.local.mo2 import papelera
from sky_claw.local.mo2.grass_consumo import (
    GrassCacheHelperSinCacheError,
    PermisoDeActivacionGrass,
    es_gch_o_no_inspeccionable,
    exigir_registro_permitido,
    exigir_transicion_permitida,
)
from sky_claw.local.mo2.papelera import PapeleraError

logger = logging.getLogger(__name__)

_T = TypeVar("_T")


def _rmtree_force(path: pathlib.Path) -> None:
    """Borra *path* recursivamente, limpiando el read-only de Windows.

    Los mods extraídos y los ``.git`` traen archivos de sólo-lectura que hacen
    fallar el borrado; ``limpiar_readonly=True`` suma el bit de escritura y
    reintenta **por entrada**, sólo ante el fallo.

    Delega en :func:`~sky_claw.app.security.links.rmtree_link_aware` en vez de
    usar ``shutil.rmtree``: éste es ciego a los junctions de Windows en la raíz
    y en cualquier nivel anidado, así que atravesaba el reparse point y borraba
    el árbol destino. Este helper además estaba **duplicado** en
    ``profile_sandbox.py`` (su propio docstring lo declaraba), y su limpieza de
    read-only usaba un ``os.walk`` previo que desciende por junctions — llegaba
    a chmodear el árbol ajeno antes de borrarlo.

    A diferencia de ``rmtree(ignore_errors=True)``, nunca deja un directorio a
    medio borrar en silencio: un fallo que persiste tras el reintento se propaga.
    """
    rmtree_link_aware(path, limpiar_readonly=True)


# TASK-011: Default timeout for game-launch *spawn* verification (seconds).
# ModOrganizer.exe is a long-running GUI process; we only verify that the
# OS registered the PID, we do NOT wait for the process to finish.
DEFAULT_SPAWN_TIMEOUT = 5


_esperar_reemplazo = contextvars.ContextVar("esperar_reemplazo_modlist", default=False)


@contextlib.contextmanager
def esperar_reemplazo_de_modlist() -> Iterator[None]:
    """Retiene los candados durante el rename sólo en la tarea que va a releer tras cancelar."""
    token = _esperar_reemplazo.set(True)
    try:
        yield
    finally:
        _esperar_reemplazo.reset(token)


async def _write_modlist_atomic(path: pathlib.Path, lines: list[str], *, bom: bool = True) -> None:
    """Write *lines* to *path* with UTF-8 BOM, using an atomic tmp->rename swap.

    Each line is normalised to end with ``\\n`` so MO2 is happy on all
    platforms.  The file is first written to a uniquely-named temporary
    file with ``encoding="utf-8-sig"`` (which prepends the BOM
    automatically), then renamed over the original so the swap is atomic.
    """
    tmp: pathlib.Path = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    normalised = [(line if line.endswith("\n") else line.rstrip("\r\n") + "\n") for line in lines]
    try:
        async with aiofiles.open(tmp, mode="w", encoding="utf-8-sig" if bom else "utf-8") as fh:
            await fh.writelines(normalised)
        if _esperar_reemplazo.get():
            # Cancelar el await no detiene os.replace en su hilo. Sólo esta
            # fase necesita terminar antes de que el chat relea el perfil.
            from sky_claw.local.tools._dir_rollback import mutar_hasta_terminal

            await mutar_hasta_terminal(os.replace, tmp, path)
        else:
            await asyncio.to_thread(os.replace, tmp, path)
    except Exception:
        # Clean up orphaned tmp if write or rename fails
        with contextlib.suppress(OSError):
            await asyncio.to_thread(tmp.unlink, missing_ok=True)
        raise


def _leer_lineas_del_modlist(path: pathlib.Path) -> list[str]:
    """Líneas actuales del ``modlist.txt`` (``[]`` si todavía no existe) para el embudo de escritura."""
    try:
        return path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    except FileNotFoundError:
        return []


def _clave_de_nombre_de_mod(nombre: str) -> str:
    """Identidad de un nombre de mod en ``modlist.txt``: **sin distinguir mayúsculas** (#838).

    MO2 resuelve ``mods/<Nombre>`` contra un sistema de archivos de Windows, que no
    distingue mayúsculas: ``X`` y ``x`` son el MISMO mod. ``ganadores._exigir_enabled``
    ya lo asume —rechaza el perfil que trae el mismo nombre dos veces comparando con
    ``lower()``—, así que los mutadores del modlist tienen que usar esa misma
    identidad. Con la comparación exacta que tenían, ``add_mod_to_modlist("X")``
    sobre un perfil con ``+x`` no lo reconocía como presente: agregaba un segundo
    ``+X`` y dejaba un perfil que el diagnóstico de overlay rechazaba, sin aviso.

    Se usa ``lower()`` y **no** ``casefold()``, por la misma razón que
    ``vfs_attestation._case_insensitive_key``: ``casefold`` colapsa pares que NTFS
    **no** unifica (``Straße`` / ``Strasse``) y fabricaría un «ya presente» —o un
    duplicado— que no existe. ``tests/test_mo2_ganadores.py`` congela el mismo límite
    para los duplicados del modlist.

    La función devuelve **sólo** la clave de comparación; la grafía que ya está en el
    archivo es la que se conserva al escribir (ver ``add_mod_to_modlist``).
    """
    return nombre.lower()


@dataclass(frozen=True, slots=True)
class ModADesinstalar:
    """Lo que el operador tiene que saber ANTES de aprobar una desinstalación (solo lectura).

    Es también lo que aprobó: ``desinstalar_mod`` lo compara con lo que hay al momento de mover.
    """

    #: El nombre real de la carpeta, no lo que escribió el modelo.
    nombre: str
    activo_en: tuple[str, ...]
    deshabilitado_en: tuple[str, ...]
    plugins: tuple[str, ...]
    #: ``(nombre, tamaño, fecha)`` de cada plugin: reescribirlo en el lugar no cambia ni su nombre ni la carpeta.
    huella_de_plugins: tuple[tuple[str, int, int], ...]
    #: ``(st_dev, st_ino)`` de la carpeta: una reinstalación con el mismo nombre es otra carpeta.
    identidad: tuple[int, int]
    #: No cambia qué se aprobó: si MO2 se abrió en la espera, alcanza con el aviso del final.
    mo2_abierto: bool = field(compare=False)


@dataclass(frozen=True, slots=True)
class CambioDeEstado:
    """Lo que haría activar o desactivar un mod en un perfil (solo lectura), para preguntarlo antes."""

    #: El nombre como figura en el perfil, no lo que escribió el modelo.
    nombre: str
    #: El mod ya está como se pide: no hay nada que cambiar ni que aprobar.
    ya_esta: bool


@dataclass(frozen=True, slots=True)
class ModDesinstalado:
    nombre: str
    papelera: pathlib.Path
    perfiles: tuple[str, ...]
    #: Perfiles cuyo ``modlist.txt`` no se pudo escribir: siguen nombrando un mod que ya no está.
    perfiles_sin_actualizar: tuple[str, ...]
    mo2_abierto: bool


@dataclass(frozen=True, slots=True)
class ModRestaurado:
    nombre: str
    perfiles: tuple[str, ...]
    #: Perfiles donde estaba activo y volvió apagado porque la política de pasto no deja encenderlo.
    perfiles_deshabilitado: tuple[str, ...]
    #: Perfiles que ya no existen o no se pudieron escribir.
    perfiles_sin_actualizar: tuple[str, ...]
    #: Alguno de esos se puede completar: la ficha sigue en la papelera y restaurar de nuevo lo termina.
    se_puede_completar: bool


@dataclass(frozen=True, slots=True)
class _PerfilConElMod:
    ruta: pathlib.Path
    despues: list[str]
    bom: bool
    entrada: papelera.EntradaEnPerfil


def _tiene_bom(path: pathlib.Path) -> bool:
    with path.open("rb") as fh:
        return fh.read(3) == b"\xef\xbb\xbf"


def _es_archivo(path: pathlib.Path) -> bool:
    """``is_file`` que no esconde errores: desde Python 3.14 ese dice ``False`` ante cualquiera, también sin permisos."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _nota_de_apagados(perfiles: list[str]) -> str:
    """Para un error de restauración: lo que ya se deshabilitó no se deshace, y el reintento puede no saberlo."""
    return f" (quedó deshabilitado en: {papelera.resumir(perfiles)})" if perfiles else ""


def _nombre_en_linea(linea: str) -> str:
    """El nombre de una entrada (``+``, ``-`` o la no administrada ``*``); vacío si no es una entrada."""
    limpia = linea.strip()
    return limpia[1:].strip() if limpia[:1] in {"+", "-", "*"} else ""


def _separar_mod(lineas: list[str], clave_del_mod: str) -> tuple[list[str], str | None, tuple[str, ...]]:
    """``(líneas sin el mod, su entrada, los nombres que tenía encima)``.

    Con entradas repetidas (un ``modlist.txt`` editado a mano) manda la habilitada: su posición es la
    prioridad efectiva, la misma regla que ``add_mod_to_modlist``.
    """
    restantes: list[str] = []
    arriba: list[str] = []
    entrada: str | None = None
    encima: tuple[str, ...] = ()
    for cruda in lineas:
        nombre, signo = _nombre_en_linea(cruda), cruda.strip()[:1]
        if nombre and signo != "*" and _clave_de_nombre_de_mod(nombre) == clave_del_mod:
            if entrada is None or (entrada[0] == "-" and signo == "+"):
                entrada, encima = f"{signo}{nombre}", tuple(arriba)
            continue
        if nombre:
            arriba.append(nombre)
        restantes.append(cruda)
    return restantes, entrada, encima


def _reponer_mod(lineas: list[str], entrada: papelera.EntradaEnPerfil, linea: str) -> list[str]:
    """Inserta ``linea`` debajo del vecino de arriba más cercano que siga en el perfil.

    Si no queda ninguno (o era el de máxima prioridad) va primero, después del encabezado ``#``.
    """
    posicion = {_clave_de_nombre_de_mod(n): i for i, cruda in enumerate(lineas) if (n := _nombre_en_linea(cruda))}
    for vecino in reversed(entrada.encima):
        if (indice := posicion.get(_clave_de_nombre_de_mod(vecino))) is not None:
            return [*lineas[: indice + 1], f"{linea}\n", *lineas[indice + 1 :]]
    primero = 0
    while primero < len(lineas) and (not lineas[primero].strip() or lineas[primero].strip().startswith("#")):
        primero += 1
    return [*lineas[:primero], f"{linea}\n", *lineas[primero:]]


def _procesos_de_modding_abiertos() -> frozenset[str]:
    """``modorganizer.exe``/``skyrimse.exe``/``skse64_loader.exe`` abiertos. Si no se puede saber, falla cerrado."""
    from sky_claw.local.tools import grass_publicacion as gp  # import diferido: sin ciclos con ``local.tools``

    try:
        return frozenset(n.lower() for n in gp.listar_procesos()) & gp.PROCESOS_QUE_BLOQUEAN
    except Exception as exc:
        raise PapeleraError(f"No pude verificar si Skyrim y Mod Organizer están cerrados: {exc}") from exc


_PROCESO_DE_MO2 = "modorganizer.exe"


async def _hasta_terminal(corrutina: Coroutine[Any, Any, _T]) -> _T:
    """Corre ``corrutina`` y retiene al caller hasta que termina, aunque lo cancelen.

    El router corta una tool por tiempo CANCELÁNDOLA. Una desinstalación son varias escrituras (mover
    la carpeta y editar cada perfil): cortarla en el medio soltaría el candado con el trabajo por la
    mitad. Misma mecánica que ``_dir_rollback.mutar_hasta_terminal``, para una corrutina.
    """
    from sky_claw.local.tools._dir_rollback import _esperar_hasta_terminal, _track  # diferido: sin ciclos

    tarea = _track(asyncio.ensure_future(corrutina))
    if await _esperar_hasta_terminal(tarea):
        if not tarea.cancelled() and (falla := tarea.exception()) is not None:
            logger.error("La operación terminó con error mientras el caller estaba cancelado", exc_info=falla)
        raise asyncio.CancelledError
    resultado: _T = tarea.result()
    return resultado


class ModlistParseError(Exception):
    """Raised when a modlist.txt line cannot be parsed."""


SPAWN_NO_CREADO_ATTR = "mo2_spawn_no_creado"


def marcar_spawn_no_creado(exc: BaseException) -> None:
    """Prueba explícita de que ``launch_game`` rechazó ANTES de crear proceso alguno."""
    setattr(exc, SPAWN_NO_CREADO_ATTR, True)


def spawn_no_creado(exc: BaseException | None) -> bool:
    """``True`` sólo si la excepción lleva la prueba de que no se creó proceso."""
    return exc is not None and getattr(exc, SPAWN_NO_CREADO_ATTR, False) is True


class GameLaunchTimeoutError(RuntimeError):
    """Raised when the game launch subprocess fails to appear in the process table."""

    def __init__(self, timeout: int) -> None:
        super().__init__(f"Game launch timed out after {timeout}s")
        self.timeout = timeout


class MO2Controller:
    """Controller for a portable Mod Organizer 2 instance.

    TASK-011: All external process invocations are fully async with
    timeouts and zombie prevention.  Blocking I/O is wrapped in
    ``asyncio.to_thread``.
    """

    def __init__(
        self,
        install_root: pathlib.Path | None = None,
        path_validator: PathValidator | None = None,
        launch_timeout: int = DEFAULT_SPAWN_TIMEOUT,
        *,
        data_root: pathlib.Path | None = None,
        mods_dir: pathlib.Path | None = None,
        mo2_root: pathlib.Path | None = None,
        game_path: pathlib.Path | None = None,
    ) -> None:
        if path_validator is None:
            raise ValueError("path_validator es obligatorio")

        legacy_root = mo2_root or (install_root if data_root is None and mods_dir is None else None)

        if legacy_root is not None and data_root is None and mods_dir is None:
            # Modo legacy portable: install == data, mods == data / "mods"
            if mo2_root is not None and install_root is not None and mo2_root.resolve() != install_root.resolve():
                raise ValueError("mo2_root e install_root divergen en modo legacy")
            self._install_root = legacy_root.resolve()
            self._data_root = self._install_root
            self._mods_dir = (self._data_root / "mods").resolve()
        else:
            # Modo explícito: install_root, data_root y mods_dir son OBLIGATORIOS.
            # Se rechazan combinaciones parciales sin fallback silencioso.
            if not (install_root is not None and data_root is not None and mods_dir is not None):
                raise ValueError(
                    "MO2Controller en modo explícito exige install_root, data_root y mods_dir. "
                    "No se permiten combinaciones parciales."
                )
            if mo2_root is not None and mo2_root.resolve() != install_root.resolve():
                raise ValueError("mo2_root diverge de install_root")
            self._install_root = path_validator.validate(install_root)
            self._data_root = path_validator.validate(data_root)
            self._mods_dir = path_validator.validate(mods_dir)

        if game_path is not None:
            path_validator.validate(game_path)
        self._game_path = game_path  # conservar la grafía cruda para comprobar enlaces al inspeccionar

        self._root = self._install_root  # alias legacy para self.root
        self._validator = path_validator
        self._modlist_lock = asyncio.Lock()
        self._spawn_timeout = launch_timeout
        # M-8: ModOrganizer.exe lanzados por ESTA instancia, indexados por PID →
        # ``create_time`` (identidad estable contra reuso de PID del SO; ``None``
        # si no se pudo leer al lanzar). close_game mata SÓLO estos árboles (+
        # descendientes), no los procesos homónimos del host. Es un dict (no un
        # solo PID) para no perder un MO2 previo si se relanzó sin cerrar, y cada
        # PID se registra ANTES de verificar el spawn para no dejar huérfanos si
        # MO2 muere o la operación se cancela durante la verificación (§1.1/§1.2).
        self._launched_procs: dict[int, float | None] = {}
        # Serializa la región snapshot→matar→pop de close_game: dos close_game
        # concurrentes tomarían el mismo snapshot y matarían el árbol dos veces
        # (el segundo kill es no-op hoy, pero el lock lo blinda ante un futuro
        # sin GIL — verificación auditoría PRs #300-#304, follow-up H1).
        # launch_game NO toma este lock: registra el PID con una escritura de
        # dict plana (atómica) para no reabrir la ventana de huérfano de #302 si
        # la task se cancela esperando el lock (review Codex #305 C1).
        self._procs_lock = asyncio.Lock()

    @property
    def install_root(self) -> pathlib.Path:
        return self._install_root

    @property
    def data_root(self) -> pathlib.Path:
        return self._data_root

    @property
    def game_path(self) -> pathlib.Path | None:
        return self._game_path

    @property
    def mods_dir(self) -> pathlib.Path:
        return self._mods_dir

    @property
    def root(self) -> pathlib.Path:
        """Alias legacy de install_root para compatibilidad de callers externos."""
        return self._install_root

    async def read_modlist(
        self,
        profile: str = "Default",
    ) -> AsyncGenerator[tuple[str, bool], None]:
        """Parse ``modlist.txt`` for *profile*, yielding ``(mod_name, enabled)``.

        Each line in MO2's ``modlist.txt`` follows the format::

            +ModName   (enabled)
            -ModName   (disabled)
            *ModName   (unmanaged / separator -- skipped)

        Yields one tuple per valid mod entry, consuming O(1) memory.
        Corrupt or unparseable lines are logged and skipped.
        """
        assert_safe_component(profile, field="profile")
        modlist_path = self._data_root / "profiles" / profile / "modlist.txt"
        validated = self._validator.validate(modlist_path)

        async with aiofiles.open(validated, encoding="utf-8-sig") as fh:
            async for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue

                prefix = line[0]
                if prefix == "*":
                    continue

                if prefix not in ("+", "-"):
                    logger.warning("Skipping unparseable modlist line: %r", line)
                    continue

                mod_name = line[1:].strip()
                if not mod_name:
                    logger.warning("Skipping empty mod name in line: %r", line)
                    continue

                yield mod_name, (prefix == "+")

    async def _escribir_modlist(
        self,
        path: pathlib.Path,
        lines: list[str],
        *,
        perfil: str,
        bom: bool = True,
        permiso: PermisoDeActivacionGrass | None = None,
    ) -> None:
        """ÚNICA salida a disco del ``modlist.txt``: aplica la política de consumo y escribe.

        Toda escritura del modlist cruza este método (lo ancla por AST
        ``tests/test_grass_consumo_embudo.py``): la política solo protege si TODOS los
        mutadores participan. Se evalúa la transición estado anterior → ``lines`` con
        :func:`~sky_claw.local.mo2.grass_consumo.exigir_transicion_permitida`, que rechaza
        habilitar Grass Cache Helper NG sin caché de pasto (deja Skyrim sin pasto y sin
        error). El estado anterior se relee del disco bajo ``_modlist_lock`` (que el caller
        ya tiene tomado), así la política no depende de lo que cada mutador creyó leer.
        Si la política rechaza, el archivo queda byte-idéntico.
        """
        antes = await asyncio.to_thread(_leer_lineas_del_modlist, path)
        await asyncio.to_thread(
            exigir_transicion_permitida,
            data_root=self.data_root,
            game_path=self.game_path,
            antes=antes,
            despues=lines,
            mods_dir=self._mods_dir,
            perfil=perfil,
            permiso=permiso,
        )
        await _write_modlist_atomic(path, lines, bom=bom)

    async def add_mod_to_modlist(
        self,
        mod_name: str,
        profile: str = "Default",
        *,
        highest_priority: bool = False,
        priority: str | None = None,
    ) -> None:
        """Add *mod_name* as enabled (``+``) to the profile modlist.

        If *highest_priority* is True (or *priority* == "highest"), the mod is
        inserted at the top of the mod list (highest priority in MO2's physical
        order, right after any leading comments/header). If the mod is already
        present in the modlist (enabled or disabled), it is moved cleanly to
        highest priority without duplication.

        If *highest_priority* is False (default), the mod is appended to the
        bottom of the modlist (lowest priority) if absent. If it is already
        present but disabled (``-``), it is flipped to ``+`` in place,
        preserving its position. An already-enabled entry is left unchanged; if the
        file already carries the same ``+X`` more than once (only possible by
        hand-editing ``modlist.txt``) it is NOT repaired: a warning is logged and
        the repeated ``+X`` entries are kept as they are (any ``-X`` is still
        discarded). ``read_enabled_mods`` still returns both entries; it is
        ``ganadores._exigir_enabled`` that rejects the repeated name, until the
        operator fixes the profile in MO2.

        **La identidad del mod no distingue mayúsculas** (#838): ``X`` y ``x`` son
        el mismo mod —MO2 resuelve ``mods/<Nombre>`` sobre un sistema de archivos
        de Windows—, así que ``add_mod_to_modlist("X")`` sobre un perfil con ``+x``
        es un no-op, ``-x`` se habilita en su lugar, y ``highest_priority=True``
        mueve la entrada existente en vez de duplicarla. La comparación usa
        :func:`_clave_de_nombre_de_mod`, la misma de ``ganadores._exigir_enabled``.
        Lo que se **conserva** es la grafía que ya está en el archivo: el nombre lo
        escribió el operador y reescribirlo sería tocar su ``modlist.txt`` sin que
        el caller lo haya pedido. Sólo se usa la grafía del caller cuando el mod no
        estaba en el perfil.

        Args:
            mod_name: The mod directory name (e.g. ``"Requiem"``).
            profile: MO2 profile name.
            highest_priority: Whether to insert at the top of the modlist (highest priority).
            priority: Optional string priority specifier (e.g. ``"highest"`` or ``"lowest"``).
        """
        assert_safe_component(mod_name, field="mod_name")
        assert_safe_component(profile, field="profile")
        modlist_path = self._data_root / "profiles" / profile / "modlist.txt"
        validated = self._validator.validate(modlist_path)

        is_highest = highest_priority or (priority == "highest")
        clave_del_mod = _clave_de_nombre_de_mod(mod_name)

        async with self._modlist_lock:
            # Registrar es habilitar aunque la entrada ya estuviera en ``+``: el nombre pudo
            # habilitarse sin carpeta y recibir GCH después (review #1109). Se inspecciona antes
            # de cualquier ``return`` o escritura; el embudo cubre solo las transiciones.
            actuales = await asyncio.to_thread(_leer_lineas_del_modlist, validated)
            await asyncio.to_thread(
                exigir_registro_permitido,
                nombre=mod_name,
                mods_dir=self._mods_dir,
                perfil=profile,
                lineas_actuales=actuales,
            )
            # Read the existing entries (and their order) so the atomic rewrite
            # keeps them. The rewrite normalizes line endings and always writes a
            # UTF-8 BOM (not a byte-for-byte copy of the original).
            lines: list[str] = []
            # Entradas del mod pedido que ya estaban en el perfil, en orden físico:
            # (índice en `lines`, signo, nombre tal como está escrito). El
            # nombre se guarda para conservar su grafía al escribir (``x`` no se
            # reescribe como ``X``) y para que el WARNING muestre las variantes que
            # el operador tiene que corregir en MO2.
            entradas_del_mod: list[tuple[int, str, str]] = []
            # Grafía que el operador ya tenía escrita para el mod (la primera entrada
            # que coincide, habilitada o no), para conservarla al escribir.
            nombre_existente: str | None = None
            try:
                async with aiofiles.open(validated, encoding="utf-8-sig") as fh:
                    async for raw_line in fh:
                        stripped = raw_line.strip()
                        es_entrada = bool(stripped) and stripped[0] in ("+", "-")
                        nombre_en_linea = stripped[1:].strip() if es_entrada else ""
                        coincide = es_entrada and _clave_de_nombre_de_mod(nombre_en_linea) == clave_del_mod
                        if coincide:
                            if nombre_existente is None:
                                nombre_existente = nombre_en_linea
                            # Si es highest_priority, filtramos cualquier ocurrencia
                            # previa del mod (habilitado o deshabilitado, en cualquier
                            # grafía) para moverlo limpiamente.
                            if is_highest:
                                continue
                            entradas_del_mod.append((len(lines), stripped[0], nombre_en_linea))
                        lines.append(raw_line)
            except FileNotFoundError:
                pass

            if not is_highest:
                if entradas_del_mod:
                    # Entradas del mod, en orden físico. Un `modlist.txt` escrito por
                    # MO2 trae una sola; más de una solo sale de un archivo editado a mano
                    # (o de variantes de mayúsculas, que son el mismo mod en Windows).
                    habilitadas = [i for i, signo, _ in entradas_del_mod if signo == "+"]
                    deshabilitadas = [i for i, signo, _ in entradas_del_mod if signo == "-"]
                    nombres_por_indice = {i: nombre for i, _, nombre in entradas_del_mod}
                    # Una `+X` existente manda: su posición ES la prioridad efectiva del
                    # mod, así que se conserva y las `-X` se descartan. Flipear una `-X`
                    # junto a una `+X` dejaría dos habilitadas y `ganadores._exigir_enabled`
                    # falla cerrado ante un nombre repetido. Sin ninguna habilitada se
                    # flipea la primera `-X` in-place (preservar orden) y se descartan
                    # las demás: cortar en la primera dejaría un `-X` posterior vivo.
                    if len(habilitadas) > 1:
                        # No se repara: MO2 no define cuál `+X` gana y borrar una línea
                        # del usuario excede lo que pidió el caller. Solo se avisa.
                        logger.warning(
                            "Mod %r aparece habilitado %d veces en el modlist del perfil %r "
                            "(grafías encontradas: %s; el nombre se compara sin distinguir "
                            "mayúsculas); las entradas habilitadas repetidas no se reparan "
                            "(solo se descartan las deshabilitadas, si las hay); "
                            "ganadores._exigir_enabled rechazará el perfil hasta corregirlo en MO2",
                            mod_name,
                            len(habilitadas),
                            profile,
                            ", ".join(f"+{n}" for n in sorted({nombres_por_indice[i] for i in habilitadas})),
                        )
                    flipear = deshabilitadas[0] if not habilitadas and deshabilitadas else None
                    descartar = set(deshabilitadas) - {flipear}
                    if flipear is None and not descartar:
                        logger.info("Mod %r already enabled in modlist for profile %r", mod_name, profile)
                        return
                    if flipear is not None:
                        # Se conserva la grafía que ya estaba en el archivo.
                        lines[flipear] = f"+{nombres_por_indice[flipear]}\n"
                    lines = [ln for i, ln in enumerate(lines) if i not in descartar]
                    if flipear is not None:
                        logger.info(
                            "Enabled +%s in modlist for profile %r (in place)",
                            nombres_por_indice[flipear],
                            profile,
                        )
                    else:
                        logger.info(
                            "Discarded %d disabled -%s entries in modlist for profile %r",
                            len(descartar),
                            mod_name,
                            profile,
                        )
                else:
                    lines.append(f"+{mod_name}\n")
            else:
                # Posición de inserción para máxima prioridad: inmediatamente después
                # de comentarios iniciales ('#') o líneas en blanco de header.
                insert_idx = 0
                while insert_idx < len(lines):
                    line_str = lines[insert_idx].strip()
                    if line_str and not line_str.startswith("#"):
                        break
                    insert_idx += 1
                # Si el mod ya estaba (en cualquier grafía) se reusa cómo lo escribió
                # el operador; si no, la grafía del caller.
                nombre_a_escribir = mod_name if nombre_existente is None else nombre_existente
                lines.insert(insert_idx, f"+{nombre_a_escribir}\n")

            # Atomic tmp->rename rewrite (with BOM), consistent with
            # remove/toggle — a non-atomic append could expose a partial line to
            # an external reader (watcher / MO2.exe) and omit the BOM (obs #192).
            await self._escribir_modlist(validated, lines, perfil=profile)

            logger.info(
                "Added +%s to modlist for profile %r (highest_priority=%s)",
                mod_name,
                profile,
                is_highest,
            )

    async def add_mod_to_modlist_highest_priority(
        self,
        mod_name: str,
        profile: str = "Default",
    ) -> None:
        """Add *mod_name* as enabled (``+``) with highest priority in the profile modlist."""
        await self.add_mod_to_modlist(mod_name, profile=profile, highest_priority=True)

    async def aplicar_transicion_grass(
        self,
        *,
        profile: str,
        mod_de_cache: str,
        gch: str,
        activar: bool,
        permiso: PermisoDeActivacionGrass | None = None,
        retirar_mod_de_cache: bool = False,
        gch_adicionales: tuple[str, ...] = (),
    ) -> list[str]:
        """Activa o desactiva el consumo de la caché de pasto en UNA sola escritura atómica (PR-L, D-L1).

        - ``activar=True``: quita TODA entrada de ``mod_de_cache`` (habilitada o no, en cualquier grafía y
          posición) y la reinserta como ``+mod_de_cache`` con la prioridad máxima (justo después de los
          comentarios ``#`` del encabezado), y habilita ``gch`` en su lugar. Exige ``permiso``: el embudo lo
          valida y re-verifica el invariante estructural del estado resultante.
        - ``activar=False``: deshabilita ``gch`` (la vía de escape, siempre permitida). Con
          ``retirar_mod_de_cache=True`` deshabilita además toda entrada de ``mod_de_cache`` en la MISMA escritura
          (la reversión de una primera activación: el mod trae los INIs de consumo de D-L3 y no puede quedar
          habilitado); si no, el mod de caché queda donde está. ``gch_adicionales`` deshabilita en la MISMA
          escritura a los demás proveedores de GCH del perfil: apagarlos de a uno deja al siguiente habilitado
          sin caché y el embudo rechaza la escritura (la vía de escape no terminaría nunca).

        Se conserva el BOM del archivo; los finales de línea son los de la primitiva compartida
        (``_write_modlist_atomic``). ``gch`` tiene que figurar en el perfil: si no, no se escribe nada.
        Devuelve las líneas escritas.
        """
        assert_safe_component(profile, field="profile")
        assert_safe_component(mod_de_cache, field="mod_name")
        assert_safe_component(gch, field="mod_name")
        for adicional in gch_adicionales:
            assert_safe_component(adicional, field="mod_name")
        validated = self._validator.validate(self._data_root / "profiles" / profile / "modlist.txt")
        clave_del_mod = _clave_de_nombre_de_mod(mod_de_cache)
        claves_gch = {_clave_de_nombre_de_mod(nombre) for nombre in (gch, *gch_adicionales)}
        if clave_del_mod in claves_gch:
            raise ValueError("el mod de caché y Grass Cache Helper NG no pueden ser el mismo mod")
        if activar and retirar_mod_de_cache:
            raise ValueError("retirar el mod de caché sólo tiene sentido al desactivar")
        if activar and gch_adicionales:
            raise ValueError("se habilita un solo Grass Cache Helper NG: los adicionales sólo se deshabilitan")
        async with self._modlist_lock:
            crudo = await asyncio.to_thread(validated.read_bytes)
            bom = crudo.startswith(b"\xef\xbb\xbf")
            actuales = await asyncio.to_thread(_leer_lineas_del_modlist, validated)
            lineas: list[str] = []
            vistos: set[str] = set()
            for raw_line in actuales:
                linea = raw_line.strip()
                es_entrada = bool(linea) and linea[0] in ("+", "-")
                nombre_en_linea = linea[1:].strip()
                es_el_mod_de_cache = es_entrada and _clave_de_nombre_de_mod(nombre_en_linea) == clave_del_mod
                if activar and es_el_mod_de_cache:
                    continue  # se reinserta arriba: nunca duplicado ni habilitado en baja prioridad
                if retirar_mod_de_cache and es_el_mod_de_cache:
                    lineas.append(f"-{nombre_en_linea}\n")
                    continue
                clave_en_linea = _clave_de_nombre_de_mod(nombre_en_linea) if es_entrada else None
                if clave_en_linea in claves_gch:
                    vistos.add(clave_en_linea)
                    lineas.append(f"{'+' if activar else '-'}{nombre_en_linea}\n")
                    continue
                lineas.append(raw_line)
            if faltan := [n for n in (gch, *gch_adicionales) if _clave_de_nombre_de_mod(n) not in vistos]:
                raise ValueError(
                    f"'{', '.join(faltan)}' no figura en el modlist del perfil '{profile}': no se escribió nada"
                )
            if activar:
                indice = 0
                while indice < len(lineas) and (not lineas[indice].strip() or lineas[indice].strip().startswith("#")):
                    indice += 1
                lineas.insert(indice, f"+{mod_de_cache}\n")
            await self._escribir_modlist(validated, lineas, perfil=profile, bom=bom, permiso=permiso)
            logger.info(
                "Grass Cache: transición %s en el perfil %r ('%s' + '%s')",
                "activar" if activar else "desactivar",
                profile,
                mod_de_cache,
                gch,
            )
            return lineas

    async def preparar_modlist_brokered(self, profile: str) -> None:
        """Escribe el formato nativo de MO2 antes de firmar el perfil clonado."""
        assert_safe_component(profile, field="profile")
        path = self._validator.validate(self._data_root / "profiles" / profile / "modlist.txt")
        async with self._modlist_lock:
            async with aiofiles.open(path, encoding="utf-8-sig") as fh:
                lines = await fh.readlines()
            await self._escribir_modlist(path, lines, perfil=profile, bom=False)

    async def remove_mod_from_modlist(
        self,
        mod_name: str,
        profile: str = "Default",
    ) -> None:
        """Remove *mod_name* entirely from the profile modlist.

        Quita **todas** las entradas del mod, sin distinguir mayúsculas (#838): en
        Windows ``X`` y ``x`` son el mismo mod, así que dejar viva una variante que
        ``add_mod_to_modlist`` considera «ya presente» haría que desinstalar no
        desinstale. La identidad es :func:`_clave_de_nombre_de_mod`, la misma de
        ``add_mod_to_modlist`` y de ``ganadores._exigir_enabled``.

        Args:
            mod_name: The mod directory name.
            profile: MO2 profile name.
        """
        assert_safe_component(mod_name, field="mod_name")
        assert_safe_component(profile, field="profile")
        modlist_path = self._data_root / "profiles" / profile / "modlist.txt"
        validated = self._validator.validate(modlist_path)

        clave_del_mod = _clave_de_nombre_de_mod(mod_name)

        async with self._modlist_lock:
            lines: list[str] = []
            found = False
            try:
                async with aiofiles.open(validated, encoding="utf-8-sig") as fh:
                    async for raw_line in fh:
                        line = raw_line.strip()
                        if (
                            line
                            and line[0] in ("+", "-")
                            and _clave_de_nombre_de_mod(line[1:].strip()) == clave_del_mod
                        ):
                            found = True
                            continue  # Skip this line
                        lines.append(raw_line)
            except FileNotFoundError:
                return

            if not found:
                return

            await self._escribir_modlist(validated, lines, perfil=profile)
            logger.info("Removed %s from modlist for profile %r", mod_name, profile)

    async def inspeccionar_cambio_de_estado(self, mod_name: str, profile: str, enable: bool) -> CambioDeEstado | None:
        """Qué haría :meth:`toggle_mod_in_modlist`, para que el operador decida. No cambia nada.

        ``None`` si el perfil no nombra al mod: ``toggle_mod_in_modlist`` no escribiría nada y sin avisar.

        Raises:
            GrassCacheHelperSinCacheError: activarlo dejaría a Skyrim sin pasto; se rechaza antes de preguntar.
        """
        assert_safe_component(mod_name, field="mod_name")
        assert_safe_component(profile, field="profile")
        validated = self._validator.validate(self._data_root / "profiles" / profile / "modlist.txt")
        clave_del_mod = _clave_de_nombre_de_mod(mod_name)
        async with self._modlist_lock:
            lineas = await asyncio.to_thread(_leer_lineas_del_modlist, validated)
            entradas = [
                linea
                for linea in map(str.strip, lineas)
                if linea[:1] in {"+", "-"} and _clave_de_nombre_de_mod(linea[1:].strip()) == clave_del_mod
            ]
            if not entradas:
                return None
            if enable:
                await asyncio.to_thread(
                    exigir_registro_permitido,
                    nombre=mod_name,
                    mods_dir=self._mods_dir,
                    perfil=profile,
                    lineas_actuales=lineas,
                )
        signo = "+" if enable else "-"
        return CambioDeEstado(
            nombre=entradas[0][1:].strip(), ya_esta=all(entrada.startswith(signo) for entrada in entradas)
        )

    async def toggle_mod_in_modlist(
        self,
        mod_name: str,
        profile: str = "Default",
        enable: bool = True,
    ) -> None:
        """Toggle the enabled state of *mod_name* in the modlist.

        El nombre se compara sin distinguir mayúsculas (#838), igual que en
        ``add_mod_to_modlist`` y ``remove_mod_from_modlist``: con ``+x`` en el
        perfil, ``toggle_mod_in_modlist("X", enable=False)`` deshabilita ``x`` en
        vez de no encontrar nada. Al cambiar el signo se **conserva la grafía** que
        ya estaba escrita; sólo el signo cambia.

        Args:
            mod_name: The mod directory name.
            profile: MO2 profile name.
            enable: True to enable (+), False to disable (-).
        """
        assert_safe_component(mod_name, field="mod_name")
        assert_safe_component(profile, field="profile")
        modlist_path = self._data_root / "profiles" / profile / "modlist.txt"
        validated = self._validator.validate(modlist_path)

        clave_del_mod = _clave_de_nombre_de_mod(mod_name)

        async with self._modlist_lock:
            if enable:
                # Habilitar una entrada que ya está en ``+`` no escribe, pero sigue siendo un
                # registro: se inspecciona igual (review #1109). Deshabilitar siempre se permite.
                actuales = await asyncio.to_thread(_leer_lineas_del_modlist, validated)
                await asyncio.to_thread(
                    exigir_registro_permitido,
                    nombre=mod_name,
                    mods_dir=self._mods_dir,
                    perfil=profile,
                    lineas_actuales=actuales,
                )
            lines: list[str] = []
            changed = False
            target_prefix = "+" if enable else "-"

            try:
                async with aiofiles.open(validated, encoding="utf-8-sig") as fh:
                    async for raw_line in fh:
                        line = raw_line.strip()
                        if (
                            line
                            and line[0] in ("+", "-")
                            and _clave_de_nombre_de_mod(line[1:].strip()) == clave_del_mod
                        ):
                            if line[0] != target_prefix:
                                # Se conserva la grafía existente: sólo cambia el signo.
                                lines.append(f"{target_prefix}{line[1:].strip()}\n")
                                changed = True
                            else:
                                lines.append(raw_line)
                        else:
                            lines.append(raw_line)
            except FileNotFoundError:
                return

            if changed:
                await self._escribir_modlist(validated, lines, perfil=profile)
                state = "Enabled" if enable else "Disabled"
                logger.info("%s %s in modlist for profile %r", state, mod_name, profile)

    # -- Desinstalar y restaurar (papelera) --------------------------------------

    def _carpeta_a_desinstalar(self, mod_name: str) -> pathlib.Path:
        """La carpeta REAL de ``mods/`` que corresponde a ``mod_name``, sin distinguir mayúsculas.

        Sale del listado del disco y no de ``mods_dir / mod_name``: Windows también resuelve ``X.`` o
        ``X `` a ``X``, y se movería una carpeta cuyo nombre no coincide con el de los perfiles.

        Un mod que es un symlink o un junction se rechaza (junctionear un mod a otro disco es común):
        el árbol al que apunta es ajeno. Se mira la ruta cruda, antes de ``validate()``, que la
        resolvería.
        """
        clave_del_mod = _clave_de_nombre_de_mod(mod_name)
        try:
            nombres = [n for n in os.listdir(self._mods_dir) if _clave_de_nombre_de_mod(n) == clave_del_mod]
        except OSError as exc:
            raise PapeleraError(f"No pude leer la carpeta de mods '{self._mods_dir}': {exc}") from exc
        if not nombres:
            raise PapeleraError(f"No encontré ningún mod '{mod_name}' en la carpeta de mods: no cambié nada.")
        carpeta = self._mods_dir / (mod_name if mod_name in nombres else nombres[0])
        try:
            tipo_de_enlace = link_kind_or_raise_with_retry(carpeta)
        except OSError as exc:
            raise PathViolationError(
                f"No se pudo inspeccionar el mod '{carpeta.name}' antes de desinstalarlo: {exc}"
            ) from exc
        if tipo_de_enlace is not None:
            raise PathViolationError(
                f"El mod '{carpeta.name}' es un enlace ({tipo_de_enlace}), no una carpeta real: sus archivos "
                "están en otro lado. Quitá el enlace a mano si realmente querés desinstalarlo."
            )
        self._validator.validate(carpeta)
        if not carpeta.is_dir():
            raise PapeleraError(f"'{carpeta.name}' no es una carpeta de mod: no cambié nada.")
        return carpeta

    def _perfiles_con_el_mod(self, nombre: str) -> list[_PerfilConElMod]:
        """Los perfiles de la instancia que nombran al mod, con su contenido antes y después de quitarlo.

        Son TODOS y no el de la sesión: ``mods/`` es de la instancia, así que sacar la carpeta afecta a
        cada perfil que la usa. Un perfil que no se puede leer aborta antes de tocar nada.
        """
        clave_del_mod = _clave_de_nombre_de_mod(nombre)
        encontrados: list[_PerfilConElMod] = []
        perfiles = self._data_root / "profiles"
        try:
            nombres = sorted(p.name for p in perfiles.iterdir())
        except (FileNotFoundError, NotADirectoryError):
            nombres = []
        except OSError as exc:
            raise PapeleraError(f"No pude leer los perfiles de '{perfiles}', así que no cambié nada: {exc}") from exc
        for perfil in nombres:
            ruta = perfiles / perfil / "modlist.txt"
            try:
                if not _es_archivo(ruta):
                    continue
                ruta = self._validator.validate(ruta)
                antes = _leer_lineas_del_modlist(ruta)
                bom = _tiene_bom(ruta)
            except (OSError, UnicodeDecodeError) as exc:
                raise PapeleraError(f"No pude leer el perfil '{perfil}', así que no cambié nada: {exc}") from exc
            despues, linea, encima = _separar_mod(antes, clave_del_mod)
            if linea is None:
                continue
            exigir_transicion_permitida(
                data_root=self.data_root,
                game_path=self.game_path,
                antes=antes,
                despues=despues,
                mods_dir=self._mods_dir,
                perfil=perfil,
            )
            encontrados.append(
                _PerfilConElMod(
                    ruta=ruta,
                    despues=despues,
                    bom=bom,
                    entrada=papelera.EntradaEnPerfil(perfil=perfil, linea=linea, encima=encima),
                )
            )
        return encontrados

    def _preparar_desinstalacion(self, mod_name: str) -> tuple[pathlib.Path, list[_PerfilConElMod], ModADesinstalar]:
        """Todas las comprobaciones, sin mutar: lo que falla acá falla antes de mover el mod."""
        assert_safe_component(mod_name, field="mod_name")
        abiertos = _procesos_de_modding_abiertos()
        if abiertos - {_PROCESO_DE_MO2}:
            raise PapeleraError("Skyrim está abierto y está usando los mods: cerralo y volvé a pedirlo.")
        carpeta = self._carpeta_a_desinstalar(mod_name)
        perfiles = self._perfiles_con_el_mod(carpeta.name)
        try:
            datos = carpeta.stat()
            plugins = sorted(p for p in carpeta.iterdir() if p.suffix.lower() in {".esp", ".esm", ".esl"})
            huella = tuple(
                (archivo.name, del_archivo.st_size, del_archivo.st_mtime_ns)
                for plugin in plugins
                for archivo, del_archivo in iter_archivos_propios(plugin)
            )
        except OSError as exc:
            raise PapeleraError(f"No pude leer el mod '{carpeta.name}', así que no cambié nada: {exc}") from exc
        entradas = [p.entrada for p in perfiles]
        inspeccionado = ModADesinstalar(
            nombre=carpeta.name,
            activo_en=tuple(e.perfil for e in entradas if e.linea.startswith("+")),
            deshabilitado_en=tuple(e.perfil for e in entradas if e.linea.startswith("-")),
            plugins=tuple(p.name for p in plugins),
            huella_de_plugins=huella,
            identidad=(datos.st_dev, datos.st_ino),
            mo2_abierto=_PROCESO_DE_MO2 in abiertos,
        )
        return carpeta, perfiles, inspeccionado

    async def inspeccionar_desinstalacion(self, mod_name: str) -> ModADesinstalar:
        """Qué pasaría al desinstalar ``mod_name``, para que el operador decida. No cambia nada.

        Raises:
            PapeleraError: el mod no está, Skyrim está abierto o un perfil no se puede leer.
            PathViolationError: el nombre no es seguro o el mod es un enlace.
            GrassCacheHelperSinCacheError: quitarlo dejaría a Skyrim sin pasto.
        """
        async with self._modlist_lock:
            _, _, inspeccionado = await asyncio.to_thread(self._preparar_desinstalacion, mod_name)
            return inspeccionado

    async def desinstalar_mod(self, aprobado: ModADesinstalar) -> ModDesinstalado:
        """Mueve el mod a la papelera y lo quita de todos los perfiles. No borra nada.

        Recibe lo que devolvió :meth:`inspeccionar_desinstalacion`, no un nombre: entre la pregunta y la
        respuesta el mod pudo reinstalarse o cambiar de perfiles. Si ya no es lo que se aprobó, no toca nada.

        El orden es el que deja recuperable un corte en cualquier punto: primero la ficha (con estado y
        prioridad por perfil), después el rename —el paso que falla si un programa tiene archivos
        abiertos, y entonces no cambió nada—, y al final los perfiles. Un perfil que no se pudo escribir
        queda nombrando un mod ausente, que MO2 descarta solo; se informa en
        ``perfiles_sin_actualizar``.

        Raises:
            Lo mismo que :meth:`inspeccionar_desinstalacion`, que se vuelve a comprobar acá.
        """
        return await _hasta_terminal(self._desinstalar(aprobado))

    async def _desinstalar(self, aprobado: ModADesinstalar) -> ModDesinstalado:
        from sky_claw.local.tools._dir_rollback import _fs_op_with_retry  # import diferido: sin ciclos

        async with self._modlist_lock:
            carpeta, perfiles, actual = await asyncio.to_thread(self._preparar_desinstalacion, aprobado.nombre)
            if actual != aprobado:
                raise PapeleraError(
                    f"'{carpeta.name}' cambió mientras esperaba tu aprobación (otra versión, otros plugins u otros "
                    "perfiles), así que no lo toqué: volvé a pedirlo."
                )
            ficha = papelera.Ficha(
                mod=carpeta.name,
                desinstalado_en=datetime.datetime.now(datetime.UTC),
                perfiles=tuple(p.entrada for p in perfiles),
            )
            apartado = await asyncio.to_thread(papelera.crear_entrada, self._mods_dir, ficha)
            try:
                await _fs_op_with_retry(carpeta.rename, apartado.contenido)
            except OSError as exc:
                await asyncio.to_thread(papelera.quitar_entrada_vacia, apartado)
                raise PapeleraError(
                    f"No pude mover '{carpeta.name}' a la papelera, así que no cambié nada. Suele pasar cuando "
                    f"otro programa tiene archivos abiertos (Mod Organizer, xEdit, el Explorador): {exc}"
                ) from exc
            hechos: list[str] = []
            pendientes: list[str] = []
            for perfil in perfiles:
                nombre_del_perfil = perfil.entrada.perfil
                try:
                    await self._escribir_modlist(perfil.ruta, perfil.despues, perfil=nombre_del_perfil, bom=perfil.bom)
                    hechos.append(nombre_del_perfil)
                except (OSError, GrassCacheHelperSinCacheError):
                    logger.exception("No se pudo quitar '%s' del perfil '%s'", carpeta.name, nombre_del_perfil)
                    pendientes.append(nombre_del_perfil)
            logger.info("Mod '%s' movido a la papelera: %s", carpeta.name, apartado.carpeta)
            return ModDesinstalado(
                nombre=carpeta.name,
                papelera=apartado.carpeta,
                perfiles=tuple(hechos),
                perfiles_sin_actualizar=tuple(pendientes),
                mo2_abierto=actual.mo2_abierto,
            )

    async def restaurar_mod(self, mod_name: str) -> ModRestaurado:
        """Devuelve el último ``mod_name`` desinstalado, con su estado y prioridad en cada perfil.

        Exige MO2 cerrado, a diferencia de desinstalar: abierto, reescribe ``modlist.txt`` con lo que
        tiene en memoria y se perdería la posición recién devuelta. Nunca pisa un mod ya instalado.
        Si un perfil no se dejó escribir, la ficha se queda y pedirlo de nuevo completa lo que faltó.

        Raises:
            PapeleraError: no está en la papelera, ya hay un mod con ese nombre, o MO2/Skyrim abiertos.
            PathViolationError: el nombre no es seguro.
        """
        return await _hasta_terminal(self._restaurar(mod_name))

    def _preparar_restauracion(self, mod_name: str) -> tuple[papelera.ModApartado, pathlib.Path]:
        assert_safe_component(mod_name, field="mod_name")
        abiertos = _procesos_de_modding_abiertos()
        if abiertos - {_PROCESO_DE_MO2}:
            raise PapeleraError("Skyrim está abierto: cerralo y volvé a pedirlo.")
        if abiertos:
            raise PapeleraError(
                "Mod Organizer está abierto y pisaría el orden del mod restaurado: cerralo y volvé a pedirlo."
            )
        clave_del_mod = _clave_de_nombre_de_mod(mod_name)
        apartado = papelera.buscar_ultimo(
            self._mods_dir, lambda nombre: _clave_de_nombre_de_mod(nombre) == clave_del_mod, pedido=mod_name
        )
        try:
            ocupado = any(_clave_de_nombre_de_mod(n) == clave_del_mod for n in os.listdir(self._mods_dir))
        except OSError as exc:
            raise PapeleraError(f"No pude leer la carpeta de mods '{self._mods_dir}': {exc}") from exc
        if ocupado and not apartado.solo_perfiles:
            raise PapeleraError(
                f"Ya hay un mod '{apartado.ficha.mod}' instalado: desinstalalo o renombralo antes de restaurar "
                "el de la papelera. No cambié nada."
            )
        return apartado, self._mods_dir / apartado.ficha.mod

    async def _restaurar(self, mod_name: str) -> ModRestaurado:
        from sky_claw.local.tools._dir_rollback import _fs_op_with_retry  # import diferido: sin ciclos

        async with self._modlist_lock:
            apartado, destino = await asyncio.to_thread(self._preparar_restauracion, mod_name)
            apagados = await self._apagar_antes_de_devolver(apartado)
            if not apartado.solo_perfiles:
                try:
                    await _fs_op_with_retry(apartado.contenido.rename, destino)
                except OSError as exc:
                    raise PapeleraError(
                        f"No pude devolver '{destino.name}'{_nota_de_apagados(apagados)}: sigue entero en la "
                        f"papelera ({exc})."
                    ) from exc
            es_gch = await asyncio.to_thread(es_gch_o_no_inspeccionable, self._mods_dir, destino.name)
            hechos: list[str] = []
            pendientes: list[str] = []
            se_puede_completar = False
            for entrada in apartado.ficha.perfiles:
                try:
                    apagado = await self._reponer_en_perfil(entrada, es_gch=es_gch)
                except (OSError, UnicodeDecodeError, PathViolationError, GrassCacheHelperSinCacheError) as exc:
                    logger.warning("'%s' no volvió al perfil '%s'", destino.name, entrada.perfil, exc_info=True)
                    pendientes.append(entrada.perfil)
                    # Un perfil que ya no existe no va a volver por insistir.
                    se_puede_completar |= not isinstance(exc, FileNotFoundError)
                    continue
                hechos.append(entrada.perfil)
                if apagado and entrada.perfil not in apagados:
                    apagados.append(entrada.perfil)
            if not se_puede_completar:
                await asyncio.to_thread(papelera.quitar_entrada_vacia, apartado)
            logger.info("Mod '%s' restaurado desde la papelera", destino.name)
            return ModRestaurado(
                nombre=destino.name,
                perfiles=tuple(hechos),
                perfiles_deshabilitado=tuple(apagados),
                perfiles_sin_actualizar=tuple(pendientes),
                se_puede_completar=se_puede_completar,
            )

    async def _apagar_antes_de_devolver(self, apartado: papelera.ModApartado) -> list[str]:
        """Deshabilita un Grass Cache Helper NG en los perfiles que todavía lo nombran con ``+``; dice cuáles.

        Sin su carpeta esa entrada no hace nada: la enciende el rename, que no pasa por el embudo de escritura.
        Por eso se apaga ANTES, y en todos los perfiles, no solo en los de la ficha. Si uno no se deja escribir,
        ``PapeleraError``: el mod se queda en la papelera.
        """
        if not await asyncio.to_thread(es_gch_o_no_inspeccionable, apartado.carpeta, papelera.NOMBRE_DEL_CONTENIDO):
            return []
        apagados: list[str] = []
        for perfil in await asyncio.to_thread(self._perfiles_con_el_mod, apartado.ficha.mod):
            entrada = perfil.entrada
            if entrada.linea.startswith("-"):
                continue
            lineas = _reponer_mod(perfil.despues, entrada, f"-{entrada.linea[1:]}")
            try:
                await self._escribir_modlist(perfil.ruta, lineas, perfil=entrada.perfil, bom=perfil.bom)
            except (OSError, GrassCacheHelperSinCacheError) as exc:
                raise PapeleraError(
                    f"No devolví '{apartado.ficha.mod}'{_nota_de_apagados(apagados)}: el perfil '{entrada.perfil}' "
                    "todavía lo tiene activado, sin la caché de pasto dejaría a Skyrim sin pasto, y no pude "
                    f"deshabilitarlo ahí ({exc}). Sigue en la papelera."
                ) from exc
            apagados.append(entrada.perfil)
        return apagados

    async def _reponer_en_perfil(self, entrada: papelera.EntradaEnPerfil, *, es_gch: bool) -> bool:
        """Devuelve la entrada a su perfil. ``True`` si estaba activa y tuvo que volver deshabilitada.

        Con un Grass Cache Helper NG se mira cómo quedó y no quién lo apagó: pudo ser un intento anterior.

        ``FileNotFoundError`` si el perfil ya no existe: restaurar un mod no recrea perfiles.
        """
        assert_safe_component(entrada.perfil, field="profile")
        ruta = self._validator.validate(self._data_root / "profiles" / entrada.perfil / "modlist.txt")
        bom = await asyncio.to_thread(_tiene_bom, ruta)
        lineas = await asyncio.to_thread(_leer_lineas_del_modlist, ruta)
        actual = _separar_mod(lineas, _clave_de_nombre_de_mod(entrada.linea[1:]))[1]
        if actual is not None:  # ya figura (lo puso el operador, o nunca se pudo quitar): se respeta
            return es_gch and entrada.linea.startswith("+") and actual.startswith("-")
        try:
            await self._escribir_modlist(
                ruta, _reponer_mod(lineas, entrada, entrada.linea), perfil=entrada.perfil, bom=bom
            )
            return False
        except GrassCacheHelperSinCacheError as exc:
            logger.warning("'%s' vuelve deshabilitado al perfil '%s': %s", entrada.linea[1:], entrada.perfil, exc)
            apagada = f"-{entrada.linea[1:]}"
            await self._escribir_modlist(ruta, _reponer_mod(lineas, entrada, apagada), perfil=entrada.perfil, bom=bom)
            return True

    async def launch_game(self, profile: str = "Default") -> dict[str, Any]:
        """Launch Skyrim via SKSE through MO2 for the given profile.

        TASK-011: Fully async spawn verification with zombie prevention.
        ModOrganizer.exe is a long-running GUI process; we only verify
        that the OS registered the PID within ``_spawn_timeout`` seconds.
        We do **not** block waiting for the process to finish.

        Args:
            profile: The MO2 profile to use.

        Returns:
            Dict containing the PID of the spawned ModOrganizer process.

        Raises:
            FileNotFoundError: If the MO2 executable does not exist.
            GameLaunchTimeoutError: If the launch process fails to appear
                in the process table within the configured timeout.
        """
        assert_safe_component(profile, field="profile")
        mo2_exe = self._install_root / "ModOrganizer.exe"
        validated_exe = self._validator.validate(mo2_exe)

        if not validated_exe.exists():
            ausente = FileNotFoundError(f"MO2 executable not found: {validated_exe}")
            marcar_spawn_no_creado(ausente)  # todavía no se creó ningún proceso
            raise ausente

        # TASK-011: cwd must be the native filesystem path.
        # Under WSL2 this is the Linux path (/mnt/c/...); on native Windows
        # it is the Windows path (C:\...).  We do NOT translate it here.
        cwd_native = str(self._install_root)

        cmd = [str(validated_exe), "-p", profile, "moshortcut://SKSE"]

        logger.info("Launching game with command: %s", " ".join(cmd))

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=cwd_native,
                creationflags=creationflags_sin_consola(),
            )
        except FileNotFoundError:
            ausente = FileNotFoundError(f"MO2 executable not found: {validated_exe}")
            marcar_spawn_no_creado(ausente)  # create_subprocess_exec no creó el proceso
            raise ausente from None

        # §1.1: registrar el PID ANTES de verificar el spawn. Si MO2 muere (o la
        # operación se cancela) entre la verificación y el registro, un PID sin
        # trackear quedaría FUERA del alcance de close_game → MO2/Skyrim huérfano
        # corriendo el precache contra la instalación real (análisis hostil §1.1).
        # Se guarda el create_time (identidad estable) para que close_game no
        # mate un proceso ajeno si el SO reusó el PID (review Codex #302).
        create_time: float | None = None
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            create_time = psutil.Process(proc.pid).create_time()
        # Escritura de dict PLANA (atómica bajo el GIL): NO se toma _procs_lock
        # acá. Un await entre el spawn y el registro reabriría la ventana de
        # huérfano que #302 cerró — si la task se cancela esperando el lock (un
        # close_game concurrente lo sostiene durante su kill loop), el PID nunca
        # se registra y el snapshot ya tomado de close_game no lo ve (review
        # Codex #305 C1). close_game snapshotea+popea solo su snapshot, así que
        # este registro concurrente sobrevive sin necesidad del lock.
        self._launched_procs[proc.pid] = create_time

        # TASK-011: Verify the process actually spawned (short grace period).
        try:
            await asyncio.wait_for(
                _verify_pid_alive(proc.pid),
                timeout=self._spawn_timeout,
            )
        except TimeoutError:
            # Spawn failed -- el proceso nunca apareció: dejar de trackearlo y
            # limpiar el defunto. Pop plano (atómico, idempotente).
            self._launched_procs.pop(proc.pid, None)
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            logger.error(
                "Game launch process did not appear in process table for profile %r",
                profile,
            )
            raise GameLaunchTimeoutError(self._spawn_timeout) from None

        return {"pid": proc.pid, "status": "launched", "profile": profile}

    async def close_game(self) -> dict[str, Any]:
        """Attempt to forcefully close the game/MO2 tree launched by this controller.

        M-8: sólo se matan los árboles de los ModOrganizer.exe que ESTA instancia
        lanzó (los PIDs de :attr:`_launched_pids` + sus descendientes), no todos
        los procesos del host que se llamen ``skyrimse.exe``/``modorganizer.exe``.
        Así una segunda instancia de MO2/Skyrim del usuario no se ve afectada.

        §1.2: se matan TODOS los PIDs trackeados, no solo el último — si el
        crash-loop relanzó MO2 sin cerrarlo (o un cierre previo no alcanzó a
        limpiar), un MO2 viejo vivo no debe quedar huérfano (análisis hostil §1.2).

        TASK-011: The ``psutil`` iteration is wrapped in ``asyncio.to_thread`` to
        avoid blocking the event loop.

        Returns:
            Dict showing which processes were killed.
        """
        # Snapshot: se procesan SOLO estos PIDs. No se usa clear() porque un
        # launch_game concurrente podría registrar un PID nuevo mientras matamos
        # (await), y clear() lo descartaría dejándolo huérfano (review Codex
        # #302). Toda la región snapshot→matar→pop va bajo _procs_lock: dos
        # close_game concurrentes no toman el mismo snapshot ni matan el árbol
        # dos veces (el segundo ve el dict ya vaciado), y un launch_game
        # concurrente espera al lock y registra su PID DESPUÉS del pop, así que
        # no se pierde (se matará en la próxima corrida). Verificación auditoría
        # PRs #300-#304, follow-up H1.
        async with self._procs_lock:
            snapshot = sorted(self._launched_procs.items())
            if not snapshot:
                logger.info("close_game: no hay un juego lanzado por esta instancia; no-op.")
                return {"status": "closed", "killed_processes": []}

            killed: list[str] = []
            for pid, create_time in snapshot:
                killed.extend(await asyncio.to_thread(self._kill_process_tree, pid, create_time))
            for pid, _ in snapshot:
                self._launched_procs.pop(pid, None)
        pids = [pid for pid, _ in snapshot]
        logger.info("Closed game process tree(s) (pids=%s): %s", pids, killed)
        return {"status": "closed", "killed_processes": killed}

    @staticmethod
    def _kill_process_tree(pid: int, expected_create_time: float | None = None) -> list[str]:
        """Mata SÓLO el proceso ``pid`` y sus descendientes (no por nombre).

        Separado para envolver en ``asyncio.to_thread``. Best-effort: procesos ya
        muertos o sin permiso se ignoran.

        Exige la identidad observada al lanzar. Si sólo quedó el número de
        PID, Windows pudo reasignarlo a otro proceso antes del cierre.
        """
        killed: list[str] = []
        if expected_create_time is None:
            logger.warning("No se mata el árbol MO2 de PID=%s: identidad del lanzador no registrada.", pid)
            return killed
        try:
            root = psutil.Process(pid)
            if root.create_time() != expected_create_time:
                return killed
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return killed

        # Recolectar el árbol (hijos primero) antes de matar, para no perder la
        # relación padre-hijo cuando el padre muere.
        try:
            procs = root.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            procs = []
        procs.append(root)

        for proc in procs:
            try:
                name = proc.name()
                proc.kill()
                killed.append(f"{name}({proc.pid})")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return killed


async def _verify_pid_alive(pid: int) -> None:
    """Poll until *pid* is visible in the process table.

    Uses ``asyncio.to_thread`` so the synchronous ``psutil.pid_exists``
    call does not block the event loop.
    """
    for _ in range(50):  # 5 seconds total @ 0.1 s
        exists = await asyncio.to_thread(psutil.pid_exists, pid)
        if exists:
            return
        await asyncio.sleep(0.1)
    raise TimeoutError
