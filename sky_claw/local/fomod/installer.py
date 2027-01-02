"""FOMOD Installer — extract archives and install mods into MO2.

Bridges the gap between a downloaded archive and a fully installed mod
inside an MO2 portable instance.  Supports FOMOD wizard-style installers
as well as simple "dump everything" mods.

Extraction formats: ``.zip``, ``.7z``, ``.rar``.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import logging
import os
import pathlib
import re
import shutil
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import aiofiles
import aiofiles.os

from sky_claw.app.security.links import rmtree_link_aware
from sky_claw.app.security.path_validator import (
    PathValidator,
    PathViolationError,
    assert_safe_component,
    safe_join,
)
from sky_claw.local.espacio_extraccion import EspacioInsuficienteError, copiar_si_entra, extraccion_acotada
from sky_claw.local.fomod.models import CompositeDependency
from sky_claw.local.fomod.parser import FomodParseError, parse_fomod_string
from sky_claw.local.fomod.plugin_state import FileStateProvider
from sky_claw.local.fomod.resolver import FomodResolver
from sky_claw.local.thread_bridge import esperar_hilo_ininterrumpible

if TYPE_CHECKING:
    from sky_claw.local.fomod.models import FileInstall


async def async_copy2(src: pathlib.Path, dst: pathlib.Path) -> None:
    """Copia sin propagar cancelación mientras el hilo siga mutando."""
    await esperar_hilo_ininterrumpible(copiar_si_entra, src, dst)


def _promover_staging(staging: pathlib.Path, destino: pathlib.Path) -> None:
    """Publica *staging* de forma atómica y restaura el destino si falla."""
    staging_res = staging.resolve()
    destino_res = destino.resolve()
    if staging_res == destino_res or staging_res.is_relative_to(destino_res):
        raise PathViolationError(
            f"El destino de instalación {str(destino_res)!r} contiene o coincide con el staging {str(staging_res)!r}"
        )
    respaldo = destino.with_name(f".{destino.name}.skyclaw-backup-{uuid.uuid4().hex}")
    tenia_destino = destino.exists() or destino.is_symlink()
    if tenia_destino:
        os.replace(destino, respaldo)
    try:
        os.replace(staging, destino)
    except Exception:
        if tenia_destino and (respaldo.exists() or respaldo.is_symlink()):
            os.replace(respaldo, destino)
        raise
    if tenia_destino:
        try:
            rmtree_link_aware(respaldo, limpiar_readonly=True)
        except OSError:
            logger.warning("No se pudo limpiar el respaldo de instalación %s", respaldo, exc_info=True)


logger = logging.getLogger(__name__)

#: Los ``ModuleConfig.xml`` reales más grandes rondan unos pocos MB; se cargan enteros en memoria.
MAX_FOMOD_XML_BYTES = 32 * 1024 * 1024


# ------------------------------------------------------------------
# Result models
# ------------------------------------------------------------------


@dataclass
class InstallResult:
    """Outcome of a mod installation."""

    mod_name: str
    files_copied: list[str] = field(default_factory=list)
    pending_decisions: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    installed: bool = False


@dataclass
class FomodPreview:
    """Preview of FOMOD installation options."""

    mod_name: str
    has_fomod: bool
    steps: list[dict[str, Any]] = field(default_factory=list)


# ------------------------------------------------------------------
# Extraction helpers
# ------------------------------------------------------------------


def _is_safe_path(member_path: str) -> bool:
    """Reject paths with traversal, absolute, or drive-letter components (zip-slip).

    Alineado con el criterio de ``tools_installer._is_safe_path``: lexical
    estricto + ``validate_path_strict``. Un junction preexistente no se ve
    aquí; lo cierra el chequeo resuelto posterior.
    """
    try:
        from sky_claw.app.core.validators import validate_path_strict

        if pathlib.PureWindowsPath(member_path).is_absolute() or pathlib.PurePosixPath(member_path).is_absolute():
            return False
        validate_path_strict(member_path)
        return True
    except Exception:
        return False


def _is_fomod_xml_name(member_path: str) -> bool:
    """True si el entry del archive es un ``fomod/ModuleConfig.xml``.

    Comparación case-insensitive y tolerante a backslashes; se rechazan paths
    con componentes de traversal y paths absolutos — ``Path(tmp) / "C:/x"``
    reemplazaría el destino en lugar de anidarlo (escape del directorio
    temporal de lectura selectiva).
    """
    normalized = member_path.replace("\\", "/").lower()
    if not normalized.endswith("fomod/moduleconfig.xml"):
        return False
    if not _is_safe_path(member_path):
        return False
    if pathlib.PurePosixPath(normalized).is_absolute():
        return False
    return not pathlib.PureWindowsPath(normalized).drive


def _serialize_dependency(dependency: CompositeDependency | None) -> dict[str, Any] | None:
    """Representación serializable de una dependencia FOMOD (para previews)."""
    if dependency is None:
        return None
    return {
        "operator": dependency.operator,
        "flag_dependencies": [{"flag": d.flag, "value": d.value} for d in dependency.flag_deps],
        "file_dependencies": [{"file": d.file, "state": d.state.value} for d in dependency.file_deps],
        "nested": [_serialize_dependency(n) for n in dependency.nested],
    }


#: La codificación que declara el encabezado ``<?xml … encoding="…"?>``: sólo vale en el primer byte del archivo.
_ENCODING_DECLARADO = re.compile(rb"""<\?xml\s[^>]*?\sencoding\s*=\s*["']([A-Za-z][A-Za-z0-9._-]*)["']""")


def _codificacion_del_xml(datos: bytes) -> str:
    """La marca de orden de bytes y, si no hay, la declarada en el encabezado.

    Un XML en UTF-16 sin marca se reconoce por el byte nulo de su primera letra. Un ``utf-16`` declarado en un texto
    de 8 bits se contradice a sí mismo: se lee como UTF-8.
    """
    if datos.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if b"\0" in datos[:2]:
        return "utf-16-be" if datos[0] == 0 else "utf-16-le"
    declarada = _ENCODING_DECLARADO.match(datos)
    if declarada is None or declarada[1].lower() in (b"utf-8", b"utf-16", b"utf-16le", b"utf-16be"):
        return "utf-8-sig"
    return declarada[1].decode("ascii")


def _decodificar_xml_fomod(datos: bytes) -> str:
    """El mismo lector para ver las opciones y para instalar: UTF-16 (p. ej. Mysticism), ``iso-8859-1`` y demás."""
    codificacion = _codificacion_del_xml(datos)
    try:
        return datos.decode(codificacion)
    except LookupError as exc:
        raise FomodParseError(f"fomod/ModuleConfig.xml declara una codificación desconocida: {codificacion}.") from exc
    except UnicodeError as exc:
        raise FomodParseError(f"El texto de fomod/ModuleConfig.xml no es válido en {codificacion}.") from exc


def _exigir_xml_razonable(tamano: int) -> None:
    if tamano > MAX_FOMOD_XML_BYTES:
        raise FomodParseError(f"El fomod/ModuleConfig.xml es demasiado grande ({tamano} bytes): no se abre.")


def _extract_zip(archive: pathlib.Path, dest: pathlib.Path) -> None:
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(archive, "r") as zf:
        miembros = [info for info in zf.infolist() if not info.is_dir()]
        for info in miembros:
            if not _is_safe_path(info.filename):
                raise PathViolationError(f"Zip-slip detected: {info.filename!r}")
            # Symlink metadata (Unix external_attr). En Windows zipfile no materializa
            # symlinks, pero en POSIX sí: rechazamos de plano para paridad fail-closed.
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise PathViolationError(f"El archive zip contiene un enlace simbólico: {info.filename!r}")
            target_path = (dest_resolved / info.filename).resolve()
            if not target_path.is_relative_to(dest_resolved):
                raise PathViolationError(f"Path traversal detected: {info.filename!r} escapes sandbox")
        nombres = [info.filename for info in miembros]
        with extraccion_acotada(archive, dest_resolved, nombres, sum(info.file_size for info in miembros)):
            for info in miembros:
                target_path = dest_resolved / info.filename
                target_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)


def _extract_7z(archive: pathlib.Path, dest: pathlib.Path) -> None:
    try:
        import py7zr
    except ModuleNotFoundError as exc:
        raise RuntimeError("py7zr is required for .7z extraction — pip install py7zr") from exc

    dest_resolved = dest.resolve()
    with py7zr.SevenZipFile(archive, "r") as szf:
        miembros = szf.list()
        for member in miembros:
            name = member.filename
            if not _is_safe_path(name):
                raise PathViolationError(f"Zip-slip detected in 7z: {name!r}")
            # Rechazo explícito de symlink/reparse: un miembro 1 (symlink a fuera)
            # + miembro 2 (archivo bajo ese nombre) pasa el resolve() pre-vuelo
            # (el enlace aún no existe) y extractall escribe a través de él.
            if getattr(member, "is_symlink", False):
                raise PathViolationError(f"El archive 7z contiene un enlace simbólico: {name!r}")
            target_path = (dest_resolved / name).resolve()
            if not target_path.is_relative_to(dest_resolved):
                raise PathViolationError(f"Path traversal detected in 7z: {name!r} escapes sandbox")

        # All entries are validated above; extract them in a single pass.
        # py7zr's SevenZipFile is a sequential reader — calling extract() once
        # per name re-reads the compressed stream and raises CrcError on
        # py7zr >= 1.0 (the version the CVE-2026-23879 fix forces us onto).
        nombres = [str(member.filename) for member in miembros]
        with extraccion_acotada(archive, dest_resolved, nombres, sum(member.uncompressed for member in miembros)):
            szf.extractall(path=dest_resolved)


def _extract_rar(archive: pathlib.Path, dest: pathlib.Path) -> None:
    try:
        import rarfile
    except ModuleNotFoundError as exc:
        raise RuntimeError("rarfile is required for .rar extraction — pip install rarfile") from exc

    dest_resolved = dest.resolve()
    with rarfile.RarFile(archive, "r") as rf:
        miembros = [info for info in rf.infolist() if not info.is_dir()]
        for info in miembros:
            if not _is_safe_path(info.filename):
                raise PathViolationError(f"Zip-slip detected in rar: {info.filename!r}")
            if getattr(info, "is_symlink", lambda: False)():
                raise PathViolationError(f"El archive rar contiene un enlace simbólico: {info.filename!r}")
            target_path = (dest_resolved / info.filename).resolve()
            if not target_path.is_relative_to(dest_resolved):
                raise PathViolationError(f"Path traversal detected in rar: {info.filename!r} escapes sandbox")
        nombres = [info.filename for info in miembros]
        with extraccion_acotada(archive, dest_resolved, nombres, sum(info.file_size for info in miembros)):
            for info in miembros:
                target_path = dest_resolved / info.filename
                target_path.parent.mkdir(parents=True, exist_ok=True)
                with rf.open(info) as src, open(target_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)


_EXTRACTORS: dict[str, Any] = {
    ".zip": _extract_zip,
    ".7z": _extract_7z,
    ".rar": _extract_rar,
}

_SUPPORTED_EXTENSIONS = frozenset(_EXTRACTORS.keys())


# ------------------------------------------------------------------
# FOMOD Installer
# ------------------------------------------------------------------


class FomodInstaller:
    """Extract and install mods using FOMOD configuration.

    Args:
        path_validator: Sandbox validator for all file operations.
        file_state_provider: Provider of installed-file state used to evaluate
            ``fileDependency`` conditions during resolution (None = fail-closed:
            file conditions never match).
    """

    def __init__(self, path_validator: PathValidator, file_state_provider: FileStateProvider | None = None) -> None:
        self._validator = path_validator
        self.file_state_provider = file_state_provider

    def validar_archivo(self, archive_path: pathlib.Path) -> pathlib.Path:
        """Valida ``archive_path`` contra el sandbox real de la sesión, sin tocar el archivo.

        Es la misma frontera que aplican ``preview``/``install``/``read_fomod_xml``. La usa
        ``install_mod_from_archive`` ANTES del HITL: no se pide aprobar una instalación que
        el instalador va a rechazar igual (review Codex #1150). Lanza ``PathViolationError``.
        """
        return self._validator.validate(archive_path)

    async def preview(self, archive_path: pathlib.Path) -> FomodPreview:
        """Preview FOMOD installation options without full extraction.

        Args:
            archive_path: Path to the mod archive.

        Returns:
            Preview with available steps and options.
        """
        archive_path = self._validator.validate(archive_path)
        mod_name = archive_path.stem

        # RND-03: Delegar I/O síncrono (zipfile) a thread pool
        fomod_xml = await asyncio.to_thread(self.read_fomod_xml, archive_path)
        if fomod_xml is None:
            return FomodPreview(mod_name=mod_name, has_fomod=False)

        try:
            config = parse_fomod_string(fomod_xml)
        except FomodParseError as exc:
            logger.warning("FOMOD parse error in %s: %s", archive_path.name, exc)
            return FomodPreview(mod_name=mod_name, has_fomod=False)

        steps = []
        for step in config.install_steps:
            step_info: dict[str, Any] = {"name": step.name, "groups": []}
            for group in step.groups:
                group_info = {
                    "name": group.name,
                    "type": group.group_type.value,
                    # Compat: lista plana de nombres para consumidores previos.
                    "options": [p.name for p in group.plugins],
                    # Detalle estructurado para que el agente decida con
                    # descripción, tipo (Required/Recommended/Optional) y
                    # dependencias de cada opción. Los campos del dependencyType
                    # (default_type/patterns) exponen la MISMA semántica que
                    # aplica resolve_fomod, no solo el type estático.
                    "plugin_details": [
                        {
                            "name": p.name,
                            "description": p.description,
                            "image": p.image,
                            "type": p.type_descriptor.value,
                            "default_type": (
                                p.dependency_default_type.value if p.dependency_default_type is not None else None
                            ),
                            "dependency_patterns": [
                                {
                                    "type": pat.type.value,
                                    "conditions": _serialize_dependency(pat.conditions),
                                }
                                for pat in p.dependency_patterns
                            ],
                            "dependency": _serialize_dependency(p.dependency),
                        }
                        for p in group.plugins
                    ],
                }
                step_info["groups"].append(group_info)
            steps.append(step_info)

        return FomodPreview(
            mod_name=config.module_name or mod_name,
            has_fomod=True,
            steps=steps,
        )

    async def install(
        self,
        archive_path: pathlib.Path,
        mo2_mods_dir: pathlib.Path,
        selections: dict[str, list[str]] | None = None,
    ) -> InstallResult:
        """Extract and install a mod archive into MO2.

        Args:
            archive_path: Path to the mod archive.
            mo2_mods_dir: MO2 ``mods/`` directory.
            selections: FOMOD selections ``{step_name: [plugin_names]}``.

        Returns:
            Result with copied files and any pending decisions.
        """
        archive_path = self._validator.validate(archive_path)
        mo2_mods_dir = self._validator.validate(mo2_mods_dir)
        mod_name = archive_path.stem

        suffix = archive_path.suffix.lower()
        extractor = _EXTRACTORS.get(suffix)
        if extractor is None:
            return InstallResult(
                mod_name=mod_name,
                errors=[
                    f"Unsupported archive format: {suffix!r}. Supported: {', '.join(sorted(_SUPPORTED_EXTENSIONS))}"
                ],
            )

        tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="skyclaw_install_"))
        try:
            # Extract — RND-03: Delegar extracción síncrona a thread pool
            try:
                await esperar_hilo_ininterrumpible(extractor, archive_path, tmp_dir)
            except (PathViolationError, EspacioInsuficienteError):
                raise
            except Exception as exc:
                return InstallResult(
                    mod_name=mod_name,
                    errors=[f"Extraction failed: {exc}"],
                )

            # Locate FOMOD
            fomod_xml_path = self._find_fomod_xml(tmp_dir)

            if fomod_xml_path is not None:
                return await self._install_fomod(
                    tmp_dir,
                    fomod_xml_path,
                    mo2_mods_dir,
                    mod_name,
                    selections or {},
                )
            else:
                return await self._install_simple(
                    tmp_dir,
                    mo2_mods_dir,
                    mod_name,
                )
        except EspacioInsuficienteError as exc:
            # Al extraer o al copiar a ``mods/``, que puede estar en otro disco.
            return InstallResult(mod_name=mod_name, errors=[str(exc)])
        finally:
            # El dir es propio (`mkdtemp`) pero su CONTENIDO salió de extraer un
            # archive no confiable, así que un enlace ahí adentro no es
            # hipotético: `shutil.rmtree` lo habría atravesado, y con
            # `ignore_errors=True` sin dejar rastro. La primitiva borra el
            # enlace, nunca su destino.
            # `limpiar_readonly`: lo extraído de un archive trae los modos del
            # zip, y en Windows un archivo read-only hace fallar el unlink. Como
            # el fallo va dentro de `suppress(OSError)`, sin el flag el tmp
            # quedaba huérfano EN SILENCIO y la fuga de disco crecía por corrida.
            with contextlib.suppress(OSError):
                await esperar_hilo_ininterrumpible(rmtree_link_aware, tmp_dir, limpiar_readonly=True)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def read_fomod_xml(self, archive_path: pathlib.Path) -> str | None:
        """Lee ModuleConfig.xml tras validar el archive contra el sandbox."""
        validated = self._validator.validate(archive_path)
        return self._extract_fomod_xml(validated)

    def _extract_fomod_xml(self, archive_path: pathlib.Path) -> str | None:
        """Try to read fomod/ModuleConfig.xml from archive without full extraction."""
        suffix = archive_path.suffix.lower()
        if suffix == ".zip":
            return self._read_from_zip(archive_path)
        if suffix == ".7z":
            return self._read_fomod_xml_7z(archive_path)
        if suffix == ".rar":
            return self._read_fomod_xml_rar(archive_path)
        # Other formats: no selective read — the full-extract path applies.
        return None

    @staticmethod
    def _read_from_zip(archive_path: pathlib.Path) -> str | None:
        """Read FOMOD XML directly from a zip without extracting."""
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    if _is_fomod_xml_name(info.filename):
                        # Con nombres repetidos, al instalar queda la última entrada: se mide y se lee esa.
                        ultima = zf.getinfo(info.filename)
                        _exigir_xml_razonable(ultima.file_size)
                        return _decodificar_xml_fomod(zf.read(ultima))
        except (zipfile.BadZipFile, KeyError, OSError):
            pass
        return None

    @staticmethod
    def _read_fomod_xml_7z(archive_path: pathlib.Path) -> str | None:
        """Read FOMOD XML directly from a .7z without full extraction.

        py7zr >= 1.0 no expone lectura en memoria selectiva: se extrae SOLO el
        entry ``fomod/ModuleConfig.xml`` a un directorio temporal y se lee.
        """
        try:
            import py7zr
            from py7zr.exceptions import Bad7zFile, CrcError, PasswordRequired, UnsupportedCompressionMethodError
        except ModuleNotFoundError:
            # Distinguible de "el archive no tiene FOMOD" (has_fomod=False):
            # falta la dependencia opcional.
            logger.warning("py7zr no está instalado — preview de .7z degradado a sin FOMOD (%s)", archive_path)
            return None
        try:
            with py7zr.SevenZipFile(archive_path, "r") as szf:
                # Recolectar TODOS los miembros cuyo nombre es el XML FOMOD.
                # extract(targets=[name]) selecciona por nombre, no por índice:
                # si hay un regular y un symlink con el mismo nombre, materializa
                # ambos. Por eso rechazamos el archive completo si CUALQUIER
                # candidato es enlace o si hay nombres duplicados.
                candidatos = [m for m in szf.list() if _is_fomod_xml_name(m.filename)]
                if not candidatos:
                    return None
                nombres = [m.filename for m in candidatos]
                if len(set(nombres)) != len(nombres) or any(getattr(m, "is_symlink", False) for m in candidatos):
                    # Fail-closed: no extraemos. Preview queda sin FOMOD.
                    return None
                # py7zr no tiene stubs: filename es Any. Forzamos str para que
                # Path / target sea Path y read_bytes() devuelva bytes.
                target = str(candidatos[0].filename)
                _exigir_xml_razonable(candidatos[0].uncompressed)
                with tempfile.TemporaryDirectory(prefix="skyclaw_preview_") as tmp:
                    szf.extract(path=tmp, targets=[target])
                    xml_path = pathlib.Path(tmp) / target
                    # Contención post-extract: el path resuelto debe quedar dentro del tmp.
                    if not xml_path.resolve().is_relative_to(pathlib.Path(tmp).resolve()):
                        return None
                    return _decodificar_xml_fomod(xml_path.read_bytes())
        except (OSError, KeyError, Bad7zFile, CrcError, PasswordRequired, UnsupportedCompressionMethodError):
            return None
        return None

    @staticmethod
    def _read_fomod_xml_rar(archive_path: pathlib.Path) -> str | None:
        """Read FOMOD XML directly from a .rar without full extraction."""
        try:
            import rarfile
        except ModuleNotFoundError:
            logger.warning("rarfile no está instalado — preview de .rar degradado a sin FOMOD (%s)", archive_path)
            return None
        try:
            with rarfile.RarFile(archive_path, "r") as rf:
                for info in rf.infolist():
                    if _is_fomod_xml_name(info.filename):
                        # Con nombres repetidos, read() abre la última entrada: se mide esa.
                        _exigir_xml_razonable(rf.getinfo(info.filename).file_size)
                        # rarfile es import dinámico: bytes() estrecha Any a bytes.
                        data = bytes(rf.read(info.filename))
                        return _decodificar_xml_fomod(data)
        except (OSError, KeyError, rarfile.Error):
            # rarfile.Error cubre BadRarFile, RarCannotExec (sin binario
            # unrar), PasswordRequired y NeedFirstVolume — degradan a None.
            return None
        return None

    @staticmethod
    def _find_fomod_xml(extract_dir: pathlib.Path) -> pathlib.Path | None:
        """Find fomod/ModuleConfig.xml in extracted directory."""
        for candidate in extract_dir.rglob("ModuleConfig.xml"):
            if candidate.parent.name.lower() == "fomod":
                return candidate
        return None

    async def _install_fomod(
        self,
        extract_dir: pathlib.Path,
        fomod_xml_path: pathlib.Path,
        mo2_mods_dir: pathlib.Path,
        fallback_name: str,
        selections: dict[str, list[str]],
    ) -> InstallResult:
        """Install using FOMOD configuration."""
        try:
            _exigir_xml_razonable(fomod_xml_path.stat().st_size)
            config = parse_fomod_string(_decodificar_xml_fomod(fomod_xml_path.read_bytes()))
        except FomodParseError as exc:
            return InstallResult(
                mod_name=fallback_name,
                errors=[f"FOMOD parse error: {exc}"],
            )

        mod_name = assert_safe_component(config.module_name or fallback_name, field="moduleName")
        resolver = FomodResolver(config, file_state=self.file_state_provider)
        # RND-03: la resolución puede disparar el escaneo lazy del proveedor de
        # estado (rglob sobre mods/) — I/O síncrono fuera del event loop.
        result = await asyncio.to_thread(resolver.resolve, selections)

        if result.pending_decisions:
            return InstallResult(
                mod_name=mod_name,
                pending_decisions=result.pending_decisions,
            )

        # The FOMOD content root is the parent of the fomod/ directory.
        content_root = fomod_xml_path.parent.parent

        mod_dest = safe_join(mo2_mods_dir, mod_name, allow_root=False)
        staging = pathlib.Path(tempfile.mkdtemp(prefix=".skyclaw-staging-", dir=mo2_mods_dir))
        try:
            if mod_dest.is_dir():
                await esperar_hilo_ininterrumpible(
                    shutil.copytree,
                    mod_dest,
                    staging,
                    copy_function=copiar_si_entra,
                    dirs_exist_ok=True,
                    symlinks=True,
                )
            copied = await self._copy_resolved_files(
                content_root,
                staging,
                result.files,
            )
            if copied:
                await esperar_hilo_ininterrumpible(_promover_staging, staging, mod_dest)
        finally:
            if staging.exists() or staging.is_symlink():
                with contextlib.suppress(OSError):
                    await esperar_hilo_ininterrumpible(rmtree_link_aware, staging, limpiar_readonly=True)

        return InstallResult(
            mod_name=mod_name,
            files_copied=copied,
            pending_decisions=result.pending_decisions,
            installed=len(copied) > 0,
        )

    async def _install_simple(
        self,
        extract_dir: pathlib.Path,
        mo2_mods_dir: pathlib.Path,
        mod_name: str,
    ) -> InstallResult:
        """Install a simple mod (no FOMOD) by copying all files."""
        # Detect if there's a single top-level directory
        top_items = list(extract_dir.iterdir())
        if len(top_items) == 1 and top_items[0].is_dir():
            content_root = top_items[0]
            mod_name = top_items[0].name
        else:
            content_root = extract_dir

        mod_name = assert_safe_component(mod_name, field="mod_name")
        mod_dest = safe_join(mo2_mods_dir, mod_name, allow_root=False)
        staging = pathlib.Path(tempfile.mkdtemp(prefix=".skyclaw-staging-", dir=mo2_mods_dir))
        copied: list[str] = []
        try:
            if mod_dest.is_dir():
                await esperar_hilo_ininterrumpible(
                    shutil.copytree,
                    mod_dest,
                    staging,
                    copy_function=copiar_si_entra,
                    dirs_exist_ok=True,
                    symlinks=True,
                )
            for src_file in content_root.rglob("*"):
                if src_file.is_dir():
                    continue
                rel = src_file.relative_to(content_root)
                dest_file = safe_join(staging, rel, allow_root=False)

                await aiofiles.os.makedirs(dest_file.parent, exist_ok=True)
                await async_copy2(src_file, dest_file)
                copied.append(str(rel))
            if copied:
                await esperar_hilo_ininterrumpible(_promover_staging, staging, mod_dest)
        finally:
            if staging.exists() or staging.is_symlink():
                with contextlib.suppress(OSError):
                    await esperar_hilo_ininterrumpible(rmtree_link_aware, staging, limpiar_readonly=True)

        return InstallResult(
            mod_name=mod_name,
            files_copied=copied,
            installed=len(copied) > 0,
        )

    async def _copy_resolved_files(
        self,
        content_root: pathlib.Path,
        mod_dest: pathlib.Path,
        files: list[FileInstall],
    ) -> list[str]:
        """Copy resolved FOMOD files to the mod destination.

        Each ``<file source="..." destination="..."/>`` attribute pair from the
        FOMOD manifest is attacker-controlled.  We use :func:`safe_join` to
        sandbox both the source (must stay inside *content_root*) and the
        destination (must stay inside *mod_dest*) before any I/O.

        Poisoned entries are logged at CRITICAL level and skipped — the rest of
        the install continues so legitimate files are not lost.
        """
        copied: list[str] = []

        for file_install in files:
            # --- sandbox source ---
            try:
                src = safe_join(content_root, file_install.source)
            except PathViolationError as exc:
                logger.critical("FOMOD source path escapes content root — skipping entry: %s", exc)
                continue

            # El destino de un archivo puede nombrar solo la carpeta, incluida la raíz.
            dest_rel = file_install.destination
            if (not dest_rel or dest_rel.endswith("/")) and src.is_file():
                dest_rel += src.name

            # --- sandbox destination ---
            try:
                dest = safe_join(mod_dest, dest_rel)
            except PathViolationError as exc:
                logger.critical("FOMOD destination path escapes mod dest — skipping entry: %s", exc)
                continue

            if src.is_dir():
                for child in src.rglob("*"):
                    if child.is_dir():
                        continue
                    child_rel = child.relative_to(src)

                    try:
                        child_dest = safe_join(dest, child_rel, allow_root=False)
                    except PathViolationError as exc:
                        logger.critical("FOMOD child dest escapes sandbox — skipping: %s", exc)
                        continue

                    await aiofiles.os.makedirs(child_dest.parent, exist_ok=True)
                    await async_copy2(child, child_dest)
                    copied.append(str(pathlib.PurePosixPath(dest_rel) / child_rel))
            elif src.is_file():
                await aiofiles.os.makedirs(dest.parent, exist_ok=True)
                await async_copy2(src, dest)
                copied.append(str(dest_rel))
            else:
                logger.warning(
                    "FOMOD source not found: %s (in %s)",
                    file_install.source,
                    content_root,
                )

        return copied
