"""
Gestor de Snapshots de archivos para rollback.

Este módulo proporciona funcionalidad de copy-on-write para crear
respaldos de archivos antes de modificaciones, permitiendo restauración.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import pathlib
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sky_claw.aislamiento import perfil_aislado
from sky_claw.app.db.journal import UMBRAL_PENDING_HUERFANA_HORAS, JournalSnapshotError
from sky_claw.app.security import known_folders
from sky_claw.app.security.links import (
    iter_archivos_propios,
    link_kind_and_identity_or_raise,
    rmtree_link_aware,
    same_file_identity,
    tamano_de_arbol_propio,
)

logger = logging.getLogger(__name__)


# =============================================================================
# DATA CLASSES
# =============================================================================


@dataclass(frozen=True, slots=True)
class SnapshotInfo:
    """Información sobre un snapshot de archivo."""

    snapshot_id: str
    original_path: str
    snapshot_path: str
    checksum: str
    size_bytes: int
    created_at: datetime
    metadata: dict[str, Any] | None = None


@dataclass
class SnapshotStats:
    """Estadísticas del gestor de snapshots."""

    total_snapshots: int
    total_size_bytes: int
    oldest_snapshot: datetime | None
    newest_snapshot: datetime | None
    snapshots_by_extension: dict[str, int]


@dataclass
class CleanupResult:
    """Resultado de limpieza de snapshots."""

    deleted_count: int
    freed_bytes: int
    errors: list[str] = field(default_factory=list)


# =============================================================================
# FILE SNAPSHOT MANAGER
# =============================================================================


#: Centinela: Windows no contestó dónde está ``LocalAppData``. Bajo aislamiento cuenta como «toca el host»
#: (fail-closed): sin saber dónde está el perfil real no se puede probar que una ruta quede fuera.
HOST_INDETERMINADO = object()


def _localappdata_del_host() -> tuple[pathlib.PurePath, ...] | object | None:
    """Bases del ``%LOCALAPPDATA%`` REAL del operador, independientes de la variable de entorno.

    Fuente primaria: el perfil de la CUENTA por token (``GetUserProfileDirectoryW``) + ``AppData\\Local``.
    No depende de ``USERPROFILE``/``LOCALAPPDATA``, que un arnés redirige. Se suma la Known Folder si contesta
    (cubre una redirección de carpetas por política). ``None`` fuera de Windows; :data:`HOST_INDETERMINADO`
    si en Windows no contestó ninguna de las dos.
    """
    if not known_folders.plataforma_resuelve_known_folders():
        return None
    bases: list[pathlib.PurePath] = []
    perfil = known_folders.directorio_de_perfil_de_la_cuenta()
    if perfil is not None:
        bases.append(perfil / "AppData" / "Local")
    efectiva = known_folders.resolver_localappdata_efectiva()
    if efectiva is not None:
        bases.append(efectiva)
    return tuple(bases) if bases else HOST_INDETERMINADO


def toca_localappdata_del_host(ruta: pathlib.Path) -> bool:
    """¿Bajo el perfil aislado, ``ruta`` cae dentro del ``%LOCALAPPDATA%`` REAL del operador (salvo su ``Temp``)?

    Fuera del aislamiento siempre es ``False``: en producción LOOT sin VFS reescribe ese ``plugins.txt`` y DEBE
    snapshotearse. Bajo aislamiento un host indeterminado cuenta como ``True`` (fail-closed).
    """
    if not perfil_aislado():
        return False
    host = _localappdata_del_host()
    if host is None:
        return False
    if isinstance(host, pathlib.PurePath):
        host = (host,)
    if not isinstance(host, tuple):
        return True
    # ``realpath`` y no ``abspath``: un symlink o junction del rig que apunte al perfil real esquivaría la guarda
    # (``copy2`` sigue el enlace). Se resuelven las DOS rutas antes de contener y antes de la excepción de Temp.
    candidata = _canonica(ruta)
    return any(_dentro_salvo_temp(candidata, _canonica(b)) for b in host)


def _sin_prefijo_verbatim(ruta: str) -> str:
    """Quita ``\\\\?\\`` / ``\\\\?\\UNC\\``: ``ntpath.realpath`` los conserva si la entrada los trae, y una ruta
    verbatim al perfil real no tendría a la base (sin prefijo) entre sus ``parents`` (review CodeRabbit #1090)."""
    for prefijo, reemplazo in (("\\\\?\\UNC\\", "\\\\"), ("\\\\?\\", ""), ("//?/UNC/", "//"), ("//?/", "")):
        if ruta[: len(prefijo)].upper() == prefijo.upper():
            return reemplazo + ruta[len(prefijo) :]
    return ruta


def _canonica(ruta: pathlib.PurePath | str) -> pathlib.Path:
    return pathlib.Path(os.path.normcase(_sin_prefijo_verbatim(os.path.realpath(ruta))))


def _dentro_salvo_temp(candidata: pathlib.Path, base: pathlib.Path) -> bool:
    if candidata != base and base not in candidata.parents:
        return False
    # ``<LocalAppData>\\Temp`` es el TEMP por defecto de Windows: ahí viven los laboratorios del rig y el
    # ``tmp_path`` de pytest. No es perfil del operador (juego, MO2, LOOT, paquetes de la Store).
    temp = base / os.path.normcase("Temp")
    return not (candidata == temp or temp in candidata.parents)


class LocalAppDataDelHostEnAislamientoError(JournalSnapshotError):
    """Bajo ``SKYCLAW_ISOLATED`` un snapshot o restore apuntó al ``%LOCALAPPDATA%`` REAL del operador.

    Es un ``JournalSnapshotError`` a propósito: todo servicio ya trata ese error como fallo ANTES de mutar
    (``SnapshotTransactionLock`` libera el lock y propaga sin haber lanzado la herramienta).
    """


def _exigir_fuera_del_localappdata_del_host(ruta: pathlib.Path) -> None:
    """Guarda única de ``FileSnapshotManager``: toda copia de o hacia un target pasa por acá (incidente F0).

    La propiedad: *el aislamiento solo protege si TODOS los accesos participan*. Ponerla en este sumidero cubre por
    construcción al lock, a ``RollbackManager`` y a ``sync_engine``; el ancla AST de
    ``tests/test_aislamiento_localappdata.py`` congela qué métodos copian y exige que cada uno la invoque.
    """
    if toca_localappdata_del_host(ruta):
        raise LocalAppDataDelHostEnAislamientoError(
            f"Perfil aislado (SKYCLAW_ISOLATED): {ruta} está en el LOCALAPPDATA real del host. "
            "Redirigí LOCALAPPDATA al perfil del rig; no se snapshotea ni se restaura el perfil del operador."
        )


def en_ventana_de_tx(dia: datetime, *, ahora: datetime | None = None) -> bool:
    """¿La carpeta de snapshots del ``dia`` (UTC) puede tener material de una TX viva?

    REV-03. Ninguna operación real dura más de ``UMBRAL_PENDING_HUERFANA_HORAS``
    (decisión del propietario, 2026-12-04): una TX viva empezó después de
    ``ahora - umbral``, y su snapshot cayó en la carpeta de esa fecha o en una
    posterior. Esas carpetas no se borran por ningún camino de retención. Es
    el mismo umbral con el que el sweep declara huérfana una TX.
    """
    referencia = ahora if ahora is not None else datetime.now(UTC)
    limite = (referencia - timedelta(hours=UMBRAL_PENDING_HUERFANA_HORAS)).date()
    return dia.date() >= limite


def _fecha_de_carpeta(nombre: str) -> datetime | None:
    try:
        return datetime.strptime(nombre, "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError:
        return None


class FileSnapshotManager:
    """
    Gestiona snapshots de archivos para rollback.

    Utiliza copy-on-write para crear respaldos eficientes de archivos
    antes de modificaciones. Los snapshots se almacenan en un directorio
    dedicado con estructura organizada por fecha.

    Attributes:
        snapshot_dir: Directorio base para snapshots.
        max_size_bytes: Tamaño máximo total de snapshots.

    Usage:
        manager = FileSnapshotManager(
            snapshot_dir=Path("/snapshots"),
            max_size_mb=1024
        )

        # Crear snapshot antes de modificar
        snapshot = await manager.create_snapshot(Path("/data/file.txt"))

        # Restaurar si es necesario
        await manager.restore_snapshot(snapshot.snapshot_path, Path("/data/file.txt"))
    """

    def __init__(
        self,
        snapshot_dir: pathlib.Path,
        max_size_mb: int = 1024,  # 1GB por defecto
    ) -> None:
        """
        Inicializa el gestor de snapshots.

        Args:
            snapshot_dir: Directorio donde almacenar los snapshots.
            max_size_mb: Tamaño máximo en MB para todos los snapshots.

        La raíz se **resuelve**, y eso es deliberado. Los recorridos link-aware
        de este módulo no atraviesan un enlace, así que un store apuntado por un
        junction —relocalizar el almacen a otro disco es practica corriente— se
        veria VACIO: cero bytes medidos, ninguna limpieza efectiva y
        estadisticas en blanco, sin ningun error que lo delate.

        La regla, enunciada como propiedad: **la raiz es del caller y los
        enlaces de adentro no**. Quien construye el manager NOMBRO esa ruta, asi
        que seguirla es obedecerlo; un enlace que aparece dentro del arbol no lo
        nombro nadie, y ahi seguirlo es salirse del store. Resolver aca —y no
        aflojar la primitiva— mantiene esa distincion en el unico lugar que
        conoce la intencion, y deja intacta la igualdad medir==borrar que
        `tests/test_borrado_recursivo.py` ancla para una raiz enlazada.
        """
        self._snapshot_dir = snapshot_dir.resolve()
        self._max_size_bytes = max_size_mb * 1024 * 1024
        self._lock = asyncio.Lock()

    async def initialize(self) -> None:
        """Crea el directorio de snapshots si no existe."""
        self._snapshot_dir.mkdir(parents=True, exist_ok=True)
        # Re-resolver: en el constructor la ruta podia no existir todavia, y un
        # `resolve()` no estricto sobre algo ausente solo normaliza. Si el
        # directorio aparecio despues como enlace, esta es la primera vez que se
        # lo puede seguir.
        self._snapshot_dir = self._snapshot_dir.resolve()
        logger.info(
            "Snapshot manager initialized",
            extra={
                "snapshot_dir": str(self._snapshot_dir),
                "max_size_mb": self._max_size_bytes // (1024 * 1024),
            },
        )

    # =========================================================================
    # SNAPSHOT CREATION
    # =========================================================================

    async def create_snapshot(
        self,
        file_path: pathlib.Path,
        metadata: dict[str, Any] | None = None,
    ) -> SnapshotInfo:
        """
        Crea una copia de respaldo del archivo.

        Args:
            file_path: Path al archivo original.
            metadata: Metadatos adicionales para el snapshot.

        Returns:
            SnapshotInfo con información del snapshot creado.

        Raises:
            JournalSnapshotError: Si el archivo no existe o falla la copia.
        """
        _exigir_fuera_del_localappdata_del_host(file_path)
        if not file_path.exists():
            raise JournalSnapshotError(f"Cannot create snapshot: file does not exist: {file_path}")

        if not file_path.is_file():
            raise JournalSnapshotError(f"Cannot create snapshot: path is not a file: {file_path}")

        async with self._lock:
            try:
                # Generar ID único para el snapshot
                timestamp = datetime.now(UTC)
                snapshot_id = self._generate_snapshot_id(file_path, timestamp)

                # Crear estructura de directorios por fecha
                date_dir = self._snapshot_dir / timestamp.strftime("%Y-%m-%d")
                date_dir.mkdir(parents=True, exist_ok=True)

                # Nombre del archivo snapshot
                snapshot_name = f"{snapshot_id}_{file_path.name}"
                snapshot_path = date_dir / snapshot_name

                # Calcular checksum antes de copiar
                checksum = await self._calculate_checksum(file_path)
                # T1-02: stat() sincrono dentro de async with self._lock bloquea
                # el event loop. En SMB/NFS puede tardar 100ms+. Delegamos al
                # thread pool para que otras coroutinas avancen.
                file_size = await asyncio.to_thread(lambda: file_path.stat().st_size)

                # Copiar archivo (copy-on-write cuando es posible)
                await asyncio.to_thread(shutil.copy2, file_path, snapshot_path)

                # SSP-001: Persistir checksum completo en sidecar .meta.json
                meta_path = snapshot_path.with_suffix(snapshot_path.suffix + ".meta.json")
                await asyncio.to_thread(
                    meta_path.write_text,
                    json.dumps({"checksum": checksum}, ensure_ascii=False),
                    "utf-8",
                )

                # Verificar tamaño límite
                await self._enforce_size_limit()

                snapshot_info = SnapshotInfo(
                    snapshot_id=snapshot_id,
                    original_path=str(file_path),
                    snapshot_path=str(snapshot_path),
                    checksum=checksum,
                    size_bytes=file_size,
                    created_at=timestamp,
                    metadata=metadata,
                )

                logger.info(
                    "Snapshot created",
                    extra={
                        "snapshot_id": snapshot_id,
                        "original_path": str(file_path),
                        "snapshot_path": str(snapshot_path),
                        "size_bytes": file_size,
                        "checksum": checksum[:16] + "...",  # Truncated for logs
                    },
                )

                return snapshot_info

            except OSError as e:
                raise JournalSnapshotError(f"Failed to create snapshot for {file_path}: {e}") from e

    async def create_snapshot_sync(
        self,
        file_path: pathlib.Path,
        metadata: dict[str, Any] | None = None,
    ) -> SnapshotInfo:
        """
        Versión síncrona de create_snapshot para uso en contextos no async.

        Args:
            file_path: Path al archivo original.
            metadata: Metadatos adicionales.

        Returns:
            SnapshotInfo con información del snapshot creado.
        """
        _exigir_fuera_del_localappdata_del_host(file_path)
        if not file_path.exists():
            raise JournalSnapshotError(f"Cannot create snapshot: file does not exist: {file_path}")

        try:
            timestamp = datetime.now(UTC)
            snapshot_id = self._generate_snapshot_id(file_path, timestamp)

            date_dir = self._snapshot_dir / timestamp.strftime("%Y-%m-%d")
            date_dir.mkdir(parents=True, exist_ok=True)

            snapshot_name = f"{snapshot_id}_{file_path.name}"
            snapshot_path = date_dir / snapshot_name

            checksum = self._calculate_checksum_sync(file_path)
            file_size = file_path.stat().st_size

            shutil.copy2(file_path, snapshot_path)

            # SSP-001: Persistir checksum completo en sidecar .meta.json
            meta_path = snapshot_path.with_suffix(snapshot_path.suffix + ".meta.json")
            meta_path.write_text(
                json.dumps({"checksum": checksum}, ensure_ascii=False),
                encoding="utf-8",
            )

            return SnapshotInfo(
                snapshot_id=snapshot_id,
                original_path=str(file_path),
                snapshot_path=str(snapshot_path),
                checksum=checksum,
                size_bytes=file_size,
                created_at=timestamp,
                metadata=metadata,
            )

        except OSError as e:
            raise JournalSnapshotError(f"Failed to create snapshot for {file_path}: {e}") from e

    # =========================================================================
    # SNAPSHOT RESTORATION
    # =========================================================================

    async def restore_snapshot(
        self,
        snapshot_path: str | pathlib.Path,
        target: pathlib.Path,
        verify_checksum: bool = True,
    ) -> bool:
        """
        Restaura un archivo desde su snapshot.

        Args:
            snapshot_path: Path al archivo de snapshot.
            target: Path destino donde restaurar.
            verify_checksum: Si True, verifica el checksum después de restaurar.

        Returns:
            True si la restauración fue exitosa.

        Raises:
            JournalSnapshotError: Si el snapshot no existe o la verificación falla.
        """
        snapshot_file = pathlib.Path(snapshot_path)
        _exigir_fuera_del_localappdata_del_host(target)

        if not snapshot_file.exists():
            raise JournalSnapshotError(f"Snapshot file does not exist: {snapshot_path}")

        async with self._lock:
            try:
                # Crear directorio padre si no existe
                target.parent.mkdir(parents=True, exist_ok=True)

                # Si el target existe, crear backup temporal
                backup_path: pathlib.Path | None = None
                if target.exists():
                    backup_path = target.with_suffix(target.suffix + ".restore_backup")
                    await asyncio.to_thread(shutil.copy2, target, backup_path)

                # Restaurar desde snapshot
                await asyncio.to_thread(shutil.copy2, snapshot_file, target)

                # Verificar checksum si se solicita
                if verify_checksum:
                    # SSP-001: Leer checksum desde sidecar .meta.json (fuente fiable)
                    expected_checksum = self._extract_checksum_from_meta(snapshot_file)
                    if expected_checksum:
                        actual_checksum = await self._calculate_checksum(target)
                        if actual_checksum != expected_checksum:
                            # Restaurar backup si falla verificación
                            if backup_path and backup_path.exists():
                                await asyncio.to_thread(shutil.copy2, backup_path, target)
                                await asyncio.to_thread(backup_path.unlink)
                            raise JournalSnapshotError(
                                f"Checksum verification failed for {target}. "
                                f"Expected: {expected_checksum[:16]}..., "
                                f"Got: {actual_checksum[:16]}..."
                            )

                # Eliminar backup temporal si existe
                if backup_path and backup_path.exists():
                    backup_path.unlink()

                logger.info(
                    "Snapshot restored",
                    extra={
                        "snapshot_path": str(snapshot_path),
                        "target_path": str(target),
                        "verified": verify_checksum,
                    },
                )

                return True

            except OSError as e:
                raise JournalSnapshotError(f"Failed to restore snapshot {snapshot_path} to {target}: {e}") from e

    # =========================================================================
    # SNAPSHOT CLEANUP
    # =========================================================================

    async def cleanup_old_snapshots(
        self,
        days_old: int = 30,
        dry_run: bool = False,
    ) -> CleanupResult:
        """
        Elimina snapshots antiguos para liberar espacio.

        Args:
            days_old: Edad mínima en días para eliminar.
            dry_run: Si True, solo simula sin eliminar.

        Returns:
            CleanupResult con detalles de la operación.
        """
        cutoff_time = time.time() - (days_old * 24 * 60 * 60)

        deleted_count = 0
        freed_bytes = 0
        errors: list[str] = []

        # T1-02: iterdir() / is_dir() / rglob() / stat() son sincronos. En
        # directorios con miles de snapshots, mantenerlos dentro de async with
        # self._lock bloquea el event loop por 100-500ms por iteracion.
        # Delegamos las operaciones de FS a thread pools fuera y dentro del lock
        # donde sea posible.
        def _scan_dir_stats(d: pathlib.Path) -> tuple[int, int]:
            # Misma politica de enlaces que el borrado de abajo: `rglob` entra a
            # un junction y `rmtree_link_aware` no, asi que medir con uno y
            # borrar con el otro haria que `freed_bytes` reporte bytes que
            # siguen ocupados.
            return tamano_de_arbol_propio(d)

        async with self._lock:
            try:
                entries = await asyncio.to_thread(lambda: list(self._snapshot_dir.iterdir()))

                for date_dir in entries:
                    if not await asyncio.to_thread(date_dir.is_dir):
                        continue

                    # Verificar si el directorio es antiguo
                    try:
                        # SSP-003: UTC consistente con cutoff_time=time.time() (epoch UTC).
                        # time.mktime asume timezone local -> desfase de horas vs el otro método.
                        dir_dt = datetime.strptime(date_dir.name, "%Y-%m-%d").replace(tzinfo=UTC)
                        dir_timestamp = dir_dt.timestamp()
                    except ValueError:
                        # Directorio con nombre inválido, ignorar
                        continue

                    if dir_timestamp >= cutoff_time:
                        continue
                    if en_ventana_de_tx(dir_dt):
                        # REV-03: puede tener material de una TX viva.
                        continue

                    dir_size, file_count = await asyncio.to_thread(_scan_dir_stats, date_dir)

                    if not dry_run:
                        # `limpiar_readonly`: mismo motivo que en
                        # `_calc_dir_size_and_remove` mas abajo — un snapshot es
                        # una copia (`shutil.copy2`) que propaga el modo de la
                        # fuente, y sin el flag esta rama aborta con OSError a
                        # mitad del loop de limpieza por antiguedad.
                        await asyncio.to_thread(rmtree_link_aware, date_dir, limpiar_readonly=True)

                    deleted_count += file_count
                    freed_bytes += dir_size

                    logger.info(
                        "Cleaned up old snapshot directory",
                        extra={
                            "directory": str(date_dir),
                            "files_deleted": file_count,
                            "bytes_freed": dir_size,
                            "dry_run": dry_run,
                        },
                    )

            except OSError as e:
                errors.append(f"Error during cleanup: {e}")
                logger.error("Snapshot cleanup error", extra={"error": str(e)})

        return CleanupResult(deleted_count=deleted_count, freed_bytes=freed_bytes, errors=errors)

    async def cleanup_by_pattern(
        self,
        pattern: str,
        dry_run: bool = False,
    ) -> CleanupResult:
        """
        Elimina snapshots que coinciden con un patrón.

        Args:
            pattern: Patrón glob para buscar snapshots.
            dry_run: Si True, solo simula sin eliminar.

        Returns:
            CleanupResult con detalles de la operación.
        """
        deleted_count = 0
        freed_bytes = 0
        errors: list[str] = []

        async with self._lock:
            try:

                def _limpiar() -> tuple[int, int, str | None]:
                    """Enumera y borra en UN solo hilo; devuelve (borrados, bytes, error).

                    Todo junto y no un `to_thread` por archivo: el bucle corre
                    bajo `self._lock`, asi que un salto de hilo por entrada
                    mantiene el lock tomado mientras el event loop conmuta N
                    veces. Ademas deja la revalidacion y el `unlink` adyacentes
                    en el mismo hilo, que es donde la ventana tiene que ser
                    minima (review qodo-merge #416).

                    La semantica del patron la sigue poniendo `rglob`, INTACTA:
                    reimplementarla con `Path.match` la cambiaba por dos lados
                    —matcheaba contra la ruta absoluta, y perdia la recursion de
                    `a/**/x`, que rglob resuelve a `a/x`, `a/b/x` y mas hondo—.
                    Lo que aporta el recorrido link-aware es la AUTORIDAD sobre
                    que puede borrarse: `rglob` entra a un junction y devuelve
                    rutas de adentro, y el `unlink` se llevaba archivos ajenos.
                    Son dos recorridos porque son dos preguntas distintas.
                    """
                    # Dos fases, y separadas a proposito. La primera contesta
                    # QUE rutas pide el patron y no toca ningun tamaño; la
                    # segunda contesta CUANTO se llevo, y sus bytes salen del
                    # `lstat` link-aware, nunca de la entrada que devolvio
                    # `rglob`. Mezclarlas en un solo bucle hacia que el censo de
                    # `tests/test_borrado_recursivo.py` marcara este modulo como
                    # medidor crudo — con razon: leer `st_size` dentro de un
                    # recorrido sin politica de enlaces es indistinguible, desde
                    # afuera, de medir con el.
                    propios = dict(iter_archivos_propios(self._snapshot_dir))
                    candidatos = [
                        (ruta, propios[ruta])
                        for ruta in self._snapshot_dir.rglob(pattern)
                        if ruta in propios and not self._en_carpeta_protegida(ruta)
                    ]

                    borrados = 0
                    liberados = 0
                    for ruta, identidad in candidatos:
                        if dry_run:
                            borrados += 1
                            liberados += identidad.st_size
                            continue

                        # Revalidar JUSTO antes del unlink. La interseccion de
                        # arriba usa rutas LEXICAS: protege contra un enlace que
                        # ya existia al enumerar, pero no contra uno puesto
                        # despues. Si entre la enumeracion y este borrado alguien
                        # reemplaza un directorio padre por un enlace, la ruta
                        # lexica es la misma, `ruta in propios` pasa, y el unlink
                        # se lleva el archivo AJENO al que ahora resuelve.
                        # El OSError se atrapa ACA y no se deja subir. Si sube,
                        # la asignacion de `deleted_count`/`freed_bytes` de abajo
                        # nunca ocurre y quedan en cero — pero los archivos
                        # anteriores YA se borraron. El reporte diria "liberé 0
                        # bytes" con N archivos menos en disco: la cuenta
                        # divergiendo del efecto, que es el defecto que este
                        # mismo PR cierra, reintroducido al mover el bucle
                        # adentro del hilo (review qodo-merge #416).
                        try:
                            tipo, ahora = link_kind_and_identity_or_raise(ruta)
                            if ahora is None:
                                continue
                            if tipo is not None or not same_file_identity(identidad, ahora):
                                return borrados, liberados, f"La entrada cambió antes de borrarla por patrón: {ruta}"
                            ruta.unlink()
                        except OSError as exc:
                            return borrados, liberados, f"Error borrando {ruta}: {exc}"
                        borrados += 1
                        liberados += ahora.st_size
                    return borrados, liberados, None

                deleted_count, freed_bytes, manipulada = await asyncio.to_thread(_limpiar)
                if manipulada is not None:
                    errors.append(manipulada)

            except OSError as e:
                errors.append(f"Error cleaning pattern {pattern}: {e}")

        return CleanupResult(deleted_count=deleted_count, freed_bytes=freed_bytes, errors=errors)

    # =========================================================================
    # SIZE MANAGEMENT
    # =========================================================================

    def _en_carpeta_protegida(self, ruta: pathlib.Path) -> bool:
        """REV-03: ¿``ruta`` vive en una carpeta de fecha dentro de la ventana de TX viva?"""
        try:
            primera = ruta.relative_to(self._snapshot_dir).parts[0]
        except (ValueError, IndexError):
            return False
        dia = _fecha_de_carpeta(primera)
        return dia is not None and en_ventana_de_tx(dia)

    async def _enforce_size_limit(self) -> None:
        """
        Elimina snapshots más antiguos si se excede el límite de tamaño.

        Este método se llama automáticamente después de crear un snapshot.
        """
        current_size = await self._calculate_total_size()

        if current_size <= self._max_size_bytes:
            return

        logger.warning(
            "Snapshot size limit exceeded, cleaning up old snapshots",
            extra={
                "current_size_mb": current_size // (1024 * 1024),
                "max_size_mb": self._max_size_bytes // (1024 * 1024),
            },
        )

        # Ordenar directorios por fecha (más antiguo primero)
        date_dirs: list[tuple[pathlib.Path, float]] = []
        for date_dir in self._snapshot_dir.iterdir():
            if date_dir.is_dir():
                try:
                    # SSP-003: Usar UTC consistentemente (no time.mktime que asume timezone local)
                    dir_dt = datetime.strptime(date_dir.name, "%Y-%m-%d").replace(tzinfo=UTC)
                    dir_timestamp = dir_dt.timestamp()
                    if en_ventana_de_tx(dir_dt):
                        # REV-03: material posible de una TX viva. El store
                        # puede quedar sobre el límite: perder espacio es
                        # recuperable, perder el rollback no.
                        continue
                    date_dirs.append((date_dir, dir_timestamp))
                except ValueError:
                    continue

        date_dirs.sort(key=lambda x: x[1])

        # Eliminar directorios más antiguos hasta estar bajo el límite
        for date_dir, _ in date_dirs:
            if current_size <= self._max_size_bytes * 0.9:  # 90% del límite
                break

            # SSP-002: Delegar cálculo de tamaño y eliminación a thread pool
            def _calc_dir_size_and_remove(d: pathlib.Path) -> int:
                # El numero sale del MISMO recorrido que borro: son los bytes que
                # `rmtree_link_aware` efectivamente desenlazo.
                #
                # Medir aparte con `rglob` divergia en Windows —entra al junction,
                # el borrado link-aware no— y este `current_size -=` es donde se
                # paga: descuenta bytes que siguen ocupados, el loop corta en
                # `<= max*0.9` creyendo que libero espacio, y el store crece
                # pasado su limite.
                #
                # `limpiar_readonly`: cada snapshot es un `shutil.copy2` del
                # archivo original (`create_snapshot`), y `copy2` propaga los
                # metadatos de la fuente — si el mod snapshoteado estaba
                # FILE_ATTRIBUTE_READONLY en Windows (frecuente en archivos
                # extraidos de un archive), la copia queda read-only tambien. Sin
                # el flag, el borrado de ese directorio aborta con OSError a
                # mitad del loop de enforcement y el store sigue creciendo
                # pasado su limite.
                return rmtree_link_aware(d, limpiar_readonly=True)

            dir_size = await asyncio.to_thread(_calc_dir_size_and_remove, date_dir)
            current_size -= dir_size

            logger.info(
                "Removed old snapshot directory to enforce size limit",
                extra={
                    "directory": str(date_dir),
                    "freed_mb": dir_size // (1024 * 1024),
                },
            )

    async def _calculate_total_size(self) -> int:
        """Calcula el tamaño total de todos los snapshots."""

        # SSP-002: Delegar recorrido de filesystem a thread pool
        def _walk_size(directory: pathlib.Path) -> int:
            # Misma politica que el purgado que consume este numero: si arrancara
            # inflado por un junction, el enforcement se disparia sin necesidad.
            return tamano_de_arbol_propio(directory)[0]

        return await asyncio.to_thread(_walk_size, self._snapshot_dir)

    # =========================================================================
    # STATISTICS
    # =========================================================================

    async def get_stats(self) -> SnapshotStats:
        """
        Obtiene estadísticas del gestor de snapshots.

        Returns:
            SnapshotStats con información actual.
        """
        total_snapshots = 0
        total_size = 0
        oldest: datetime | None = None
        newest: datetime | None = None
        by_extension: dict[str, int] = {}

        # SSP-002: Delegar recorrido de filesystem a thread pool
        def _collect_stats(
            directory: pathlib.Path,
        ) -> tuple[int, int, datetime | None, datetime | None, dict[str, int]]:
            ts = 0
            count = 0
            old: datetime | None = None
            new: datetime | None = None
            ext_map: dict[str, int] = {}
            # Mismo recorrido link-aware que el resto del modulo: un junction
            # dentro del store inflaria estas estadisticas con bytes ajenos.
            for fp, identidad in iter_archivos_propios(directory):
                count += 1
                sz = identidad.st_size
                ts += sz
                try:
                    fd = datetime.strptime(fp.parent.name, "%Y-%m-%d")
                    if old is None or fd < old:
                        old = fd
                    if new is None or fd > new:
                        new = fd
                except ValueError:
                    pass
                ext = fp.suffix.lower()
                ext_map[ext] = ext_map.get(ext, 0) + 1
            return count, ts, old, new, ext_map

        total_snapshots, total_size, oldest, newest, by_extension = await asyncio.to_thread(
            _collect_stats, self._snapshot_dir
        )

        return SnapshotStats(
            total_snapshots=total_snapshots,
            total_size_bytes=total_size,
            oldest_snapshot=oldest,
            newest_snapshot=newest,
            snapshots_by_extension=by_extension,
        )

    # =========================================================================
    # UTILITY METHODS
    # =========================================================================

    def _generate_snapshot_id(self, file_path: pathlib.Path, timestamp: datetime) -> str:
        """Genera un ID único para el snapshot."""
        # Usar hash del path + timestamp para unicidad
        unique_string = f"{file_path}:{timestamp.isoformat()}:{time.time_ns()}"
        return hashlib.sha256(unique_string.encode()).hexdigest()[:16]

    async def _calculate_checksum(self, file_path: pathlib.Path) -> str:
        """
        Calcula el checksum SHA256 de un archivo.

        Args:
            file_path: Path al archivo.

        Returns:
            Checksum SHA256 en formato hexadecimal.
        """
        sha256_hash = hashlib.sha256()

        def _read_file() -> None:
            with open(file_path, "rb") as f:
                for chunk in iter(lambda: f.read(8192), b""):
                    sha256_hash.update(chunk)

        await asyncio.to_thread(_read_file)

        return sha256_hash.hexdigest()

    def _calculate_checksum_sync(self, file_path: pathlib.Path) -> str:
        """Versión síncrona del cálculo de checksum."""
        sha256_hash = hashlib.sha256()

        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                sha256_hash.update(chunk)

        return sha256_hash.hexdigest()

    def _extract_checksum_from_path(self, snapshot_path: pathlib.Path) -> str | None:
        """
        Extrae el checksum del nombre del archivo snapshot.

        El formato esperado es: {checksum}_{original_name}
        """
        name = snapshot_path.name
        parts = name.split("_", 1)

        if len(parts) >= 1 and len(parts[0]) == 64:
            # Checksum SHA256 completo
            return parts[0]
        elif len(parts) >= 1 and len(parts[0]) == 16:
            # Checksum truncado (no se puede verificar)
            return None

        return None

    def _extract_checksum_from_meta(self, snapshot_path: pathlib.Path) -> str | None:
        """
        SSP-001: Lee el checksum SHA256 completo desde el sidecar .meta.json.

        Args:
            snapshot_path: Path al archivo de snapshot.

        Returns:
            Checksum SHA256 de 64 caracteres hex, o None si el meta no existe/malformado.
        """
        meta_path = snapshot_path.with_suffix(snapshot_path.suffix + ".meta.json")
        if not meta_path.exists():
            return None
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            # JSON válido con otra forma también es un sidecar malformado: se trata igual que uno ilegible.
            checksum = data.get("checksum") if isinstance(data, dict) else None
            if isinstance(checksum, str) and self.validate_checksum_format(checksum):
                return checksum
        except (OSError, ValueError, json.JSONDecodeError):
            logger.warning("Failed to read snapshot meta: %s", meta_path)
        return None

    def validate_checksum_format(self, checksum: str) -> bool:
        """
        Valida que un string sea un checksum SHA256 válido.

        Args:
            checksum: String a validar.

        Returns:
            True si es un SHA256 válido (64 caracteres hex).
        """
        if len(checksum) != 64:
            return False

        try:
            int(checksum, 16)
            return True
        except ValueError:
            return False

    # =========================================================================
    # CONTEXT MANAGER
    # =========================================================================

    async def __aenter__(self) -> FileSnapshotManager:
        """Context manager entry."""
        await self.initialize()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Context manager exit."""
        pass  # No cleanup needed
