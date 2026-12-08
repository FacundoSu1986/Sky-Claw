"""Instalación transaccional del bundle Python del bridge en una instancia MO2."""

from __future__ import annotations

import json
import logging
import os
import pathlib
import shutil
import uuid
from collections.abc import Callable, Sequence

from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.app.security.links import (
    exigir_arbol_copiable_sin_reparse,
    link_kind_or_raise_with_retry,
    rmtree_link_aware,
)
from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.local.mo2.bridge_bundle import RUTA_DEL_BUNDLE
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import bundle_digest
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION
from sky_claw.local.tools._dir_rollback import _fs_op_with_retry_sync

logger = logging.getLogger(__name__)


class MO2BridgeInstallError(RuntimeError):
    """La instancia, configuración o actualización del bridge es inválida."""


class MO2BridgeInstaller:
    """Copia el plugin con staging + swap y rollback ante fallo."""

    def __init__(
        self,
        *,
        hardener: Callable[[pathlib.Path], None] = restrict_to_owner,
    ) -> None:
        self._hardener = hardener
        self._bundle = RUTA_DEL_BUNDLE

    def install(
        self,
        *,
        mo2_root: pathlib.Path,
        worker_executable: pathlib.Path,
        worker_prefix: Sequence[str],
        descriptor_path: pathlib.Path,
        instance_id: str,
    ) -> pathlib.Path:
        root = mo2_root.resolve()
        if not (root / "ModOrganizer.exe").is_file():
            raise MO2BridgeInstallError(f"ModOrganizer.exe no existe bajo {root}")
        worker = worker_executable.resolve()
        if not worker.is_file() or worker_executable.is_symlink():
            raise MO2BridgeInstallError("worker_executable fijo no existe o es symlink")
        try:
            instance = assert_safe_component(instance_id, field="instance_id")
        except PathViolationError as exc:
            raise MO2BridgeInstallError(str(exc)) from exc
        prefix = tuple(worker_prefix)
        if not prefix or any(not isinstance(arg, str) or not arg for arg in prefix):
            raise MO2BridgeInstallError("worker_prefix debe contener argumentos no vacíos")
        descriptor = descriptor_path.resolve()
        if not descriptor.is_absolute() or descriptor_path.is_symlink():
            raise MO2BridgeInstallError("descriptor_path debe ser absoluto y no symlink")
        if not self._bundle.is_dir():
            raise MO2BridgeInstallError(f"bundle del bridge ausente en {self._bundle}")

        plugins = root / "plugins"
        # Toda mutación del disco pasa por el reintento ante el bloqueo transitorio de AV/indexer (WinError 5/32), el
        # mismo que ``_dir_rollback`` ya tolera, y queda dentro del manejo de errores: en el rig del 2026-12-07 este
        # comando dio ``WinError 5`` sin decir en qué ruta ni en qué paso.
        try:
            _fs_op_with_retry_sync(plugins.mkdir, parents=True, exist_ok=True)
        except OSError as exc:
            logger.error("No se pudo crear la carpeta de plugins de MO2 %s: %s", plugins, exc)
            raise MO2BridgeInstallError(f"no se pudo crear la carpeta de plugins de MO2 {plugins}: {exc}") from exc
        destination = plugins / "skyclaw_bridge"
        # `link_kind` y no `is_symlink()`: éste es ciego a los junctions de
        # Windows, y el guard tenía una cadena de falla concreta — un junction
        # pasaba el chequeo, `os.replace` movía EL ENLACE a `backup`, y el
        # borrado del backup lo atravesaba y destruía el árbol destino (que acá
        # es la instalación previa del bridge del usuario).
        try:
            tipo_de_enlace = link_kind_or_raise_with_retry(destination)
        except OSError as exc:
            raise MO2BridgeInstallError(f"no se pudo inspeccionar el destino skyclaw_bridge: {exc}") from exc
        if tipo_de_enlace is not None:
            raise MO2BridgeInstallError(f"el destino skyclaw_bridge no puede ser un enlace ({tipo_de_enlace})")
        suffix = uuid.uuid4().hex
        staging = plugins / f".skyclaw_bridge.{suffix}.tmp"
        backup = plugins / f".skyclaw_bridge.{suffix}.backup"
        moved_old = False
        paso = f"copiar el bundle a {staging}"
        try:
            # La fuente se copia siguiendo enlaces: un symlink o junction dentro de ella copiaría contenido de otro lugar.
            exigir_arbol_copiable_sin_reparse(self._bundle)
            shutil.copytree(
                self._bundle,
                staging,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
            # La copia debe ser idéntica a la fuente ANTES de escribir la config por instancia (que no entra al digest):
            # el digest que registramos es el de lo que quedó en disco, no el que esperábamos copiar.
            digest = bundle_digest(self._bundle)
            if bundle_digest(staging) != digest:
                raise MO2BridgeInstallError(
                    "la copia del bundle no coincide con la fuente (copia incompleta o alterada)"
                )
            config_path = staging / "bridge_config.json"
            paso = f"escribir {config_path}"
            config_path.write_text(
                json.dumps(
                    {
                        "protocol_version": VFS_PROTOCOL_VERSION,
                        "bundle_digest": digest,
                        "instance_id": instance,
                        "descriptor_path": str(descriptor),
                        "worker_executable": str(worker),
                        "worker_prefix": list(prefix),
                    },
                    indent=2,
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            paso = f"restringir los permisos de {staging}"
            self._harden_tree(staging)
            if destination.exists():
                paso = f"apartar el bridge anterior {destination} -> {backup}"
                _fs_op_with_retry_sync(os.replace, destination, backup)
                moved_old = True
            paso = f"mover el bridge nuevo {staging} -> {destination}"
            _fs_op_with_retry_sync(os.replace, staging, destination)
        except Exception as exc:
            logger.error("No se pudo instalar el bridge MO2 al %s: %s", paso, exc, exc_info=True)
            detalle = self._deshacer_instalacion_fallida(
                staging=staging, backup=backup, destination=destination, moved_old=moved_old
            )
            raise MO2BridgeInstallError(f"no se pudo instalar el bridge (al {paso}): {exc}{detalle}") from exc
        try:
            # Llamada directa dentro del reintento (no por referencia): así el censo de `test_borrado_recursivo.py`
            # sigue viendo esta invocación y su política de `limpiar_readonly`.
            _fs_op_with_retry_sync(lambda: rmtree_link_aware(backup))
        except OSError as exc:
            # El swap ya terminó: el bridge NUEVO está instalado. Fallar acá era un falso negativo; lo que queda es un
            # residuo del bridge anterior, que se reporta con su ruta para borrarlo a mano.
            logger.warning(
                "Bridge MO2 instalado en %s, pero quedó un residuo: no se pudo borrar el bridge anterior apartado en "
                "%s (%s). Se puede borrar a mano con MO2 cerrado.",
                destination,
                backup,
                exc,
            )
        return destination.resolve()

    @staticmethod
    def _deshacer_instalacion_fallida(
        *,
        staging: pathlib.Path,
        backup: pathlib.Path,
        destination: pathlib.Path,
        moved_old: bool,
    ) -> str:
        """Deshace lo que pueda de una instalación fallida SIN tapar el error original; nunca lanza ``OSError``.

        Cada paso falla por separado y va al log. Devuelve un agregado para el mensaje de error cuando el operador tiene
        que actuar: si el bridge anterior no volvió a su lugar, se dice dónde quedó (nunca se borra: es su instalación).
        """
        detalle = ""
        if moved_old:
            restaurado = False
            try:
                if backup.exists() and not destination.exists():
                    _fs_op_with_retry_sync(os.replace, backup, destination)
                    restaurado = True
            except OSError as exc:
                logger.error("No se pudo devolver el bridge anterior de %s a %s: %s", backup, destination, exc)
            if not restaurado:
                detalle = (
                    f"; el bridge anterior quedó apartado en {backup}: con MO2 cerrado, renombralo a {destination.name}"
                )
        try:
            _fs_op_with_retry_sync(lambda: rmtree_link_aware(staging))
        except OSError as exc:
            logger.warning(
                "Quedó un residuo de la instalación fallida en %s (%s). Se puede borrar a mano con MO2 cerrado.",
                staging,
                exc,
            )
        return detalle

    def _harden_tree(self, root: pathlib.Path) -> None:
        # Archivos primero; endurecer el directorio padre al final preserva el
        # acceso del owner durante toda la preparación.
        paths = sorted(root.rglob("*"), key=lambda path: (path.is_dir(), len(path.parts)))
        for path in paths:
            self._hardener(path)
        self._hardener(root)
