"""GrassProfileManager — perfil MO2 dedicado + mod de config (PR-3 grass cache).

Fase B del Stage 8 del SOP (No Grass In Objects). En lugar de mutar el perfil
ACTIVO del usuario y sus INIs — y depender de un rollback que puede fallar (la
mitad de la matriz de riesgos de los planes externos vive ahí) — se clona el
perfil a uno **dedicado y lanzable** (``profiles/SkyClaw-GrassCache``) y todo el
ritual opera sobre esa copia:

* el **mod de configuración** (``GrassControl.ini`` con los worldspaces de Fase A
  + ``SSEDisplayTweaks.ini`` con resolución marginal), habilitado **solo** en el
  clon con máxima prioridad entre mods regulares; antes de habilitarlo se valida
  que ``overwrite`` no imponga bytes distintos (``overwrite`` permanece por encima);
* los **toggles** de mods conflictivos (ENB/Community Shaders/etc.), **solo** en
  el clon.

**El perfil real y sus INIs no se tocan nunca.** El rollback de esta fase es
simplemente ``teardown()``: borrar el clon + el mod de config.

A diferencia de :class:`~sky_claw.local.mo2.profile_sandbox.ProfileSandbox` (que
esconde el clon fuera de ``profiles/`` para que MO2 no lo liste), acá el clon
**debe** vivir en ``profiles/`` porque el crash-loop de Fase C lo lanza con
``MO2Controller.launch_game(profile="SkyClaw-GrassCache")``.

Reutiliza infraestructura existente: :class:`MO2Controller` (modlist atómico),
:class:`IniEditor` (escritura byte-fiel), :class:`PathValidator` (sandbox) y la
política ``SandboxSymlinkError`` de ``profile_sandbox``.
"""

from __future__ import annotations

import asyncio
import configparser
import contextlib
import logging
import os
import pathlib
import shutil
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sky_claw.app.security.links import (
    link_kind_and_identity_or_raise_with_retry,
    link_kind_or_raise_with_retry,
)
from sky_claw.app.security.path_validator import assert_safe_component
from sky_claw.local.mo2.grass_consumo import mods_habilitados_con_gch
from sky_claw.local.mo2.grass_overlay import (
    _SIN_MODLIST as _SIN_MODLIST_OVERLAY,
)
from sky_claw.local.mo2.grass_overlay import (
    ProveedorClasificado,
    VeredictoI2,
    capas_gch_fisicas,
    clasificar_proveedores_de_grass,
    ganador_del_overlay,
)
from sky_claw.local.mo2.ini_editor import IniEditor
from sky_claw.local.mo2.profile_sandbox import (
    ProfileNotFoundError,
    SandboxSymlinkError,
)
from sky_claw.local.mo2.vfs import MO2Controller, _rmtree_force
from sky_claw.local.mo2.vfs_attestation import (
    VfsAttestationError,
    capturar_modlist_bytes_seguro,
    digest_seccion_modlist,
    parsear_modlist_bytes,
)
from sky_claw.local.tools.gch_ini import GCH_INI_REL, GchConfig, GchIniError, leer_gch_ini
from sky_claw.local.tools.grass_ini import (
    GRASSCONTROL_REL,
    GrassControlConfig,
    GrassIniError,
    SombraEnOverwriteError,
    _read_file_bytes_link_safe,
    construir_valores_grasscontrol,
    escribir_archivo_atomico,
    escribir_grasscontrol_ini,
    leer_grasscontrol_efectivo,
    parsear_grasscontrol_ini,
    verificar_sin_sombra_en_overwrite,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sky_claw.app.security.path_validator import PathValidator

logger = logging.getLogger(__name__)

#: Referencias originales a los hooks del gate de sombra para conservar los seams
#: de monkeypatch de ``tests/test_grass_profile.py`` sin duplicar lógica.
_ORIGINAL_READ_BYTES = _read_file_bytes_link_safe
_ORIGINAL_INSPECT_LINK = link_kind_and_identity_or_raise_with_retry

#: Perfil MO2 dedicado para el ritual (visible/lanzable, en ``profiles/``).
_DEFAULT_CLONE_PROFILE = "SkyClaw-GrassCache"
#: Mod de configuración creado en ``mods/``.
_DEFAULT_CONFIG_MOD = "SkyClaw - Grass Precache Config"

#: Ruta del ``GrassControl.ini`` de NGIO-NG dentro del árbol de un mod MO2.
_GRASSCONTROL_REL = GRASSCONTROL_REL
#: Ruta del ``SSEDisplayTweaks.ini`` dentro del árbol de un mod MO2.
_SSEDISPLAYTWEAKS_REL = pathlib.PurePosixPath("SKSE/Plugins/SSEDisplayTweaks.ini")

#: ``SSEDisplayTweaks.ini`` (con secciones): ventana marginal para acelerar los
#: micro-lanzamientos entre CTDs y bajar la presión de VRAM durante el precache.
#: 800x400 es la resolución que exige el SOP §2.8 para tolerar los scans de celda.
_DEFAULT_SSEDISPLAYTWEAKS: dict[str, dict[str, str]] = {
    "Render": {
        "Resolution": "800x400",
        "Fullscreen": "false",
        "Borderless": "true",
        "BorderlessUpscale": "false",
    },
}


#: Valor de ``SetGrassLoadCreate`` con el que GCH genera (F0-E3, 113/113 celdas en el rig). Con ``0``
#: GCH deja de fijar los settings de generación (F0-E4b) y nadie en Sky-Claw los fija todavía.
_SET_GRASS_LOAD_CREATE_DE_GENERACION = 1


class GrassProfileError(Exception):
    """Error de la gestión del perfil/mod de grass (precondición o colisión)."""


@dataclass(frozen=True, slots=True)
class EvidenciaI2:
    """Constancia de que el ``grass/`` del clon es exactamente el ``overwrite`` (invariante I-2).

    La devuelve :meth:`GrassProfileManager.excluir_proveedores_de_grass` después de apagar en el clon
    los proveedores excluibles y de RE-VERIFICAR el resultado. No se puede construir con un proveedor
    que no sea ``permitido``: tenerla en la mano prueba que la verificación pasó (PR-E la consume para
    decidir el arranque sin rehacer la exclusión).

    Attributes:
        perfil_origen: Perfil del usuario (define el mod de caché propio).
        perfil_clon: Perfil descartable que se lanza.
        mods_excluidos: Mods apagados SOLO en el clon, con la grafía del ``modlist.txt``.
        proveedores: Proveedores de ``grass/`` que quedaron en el clon (a lo sumo el ``overwrite``).
        gch_habilitado: Grass Cache Helper NG participa de la generación (mismo estado que en P).
        set_grass_load_create: ``SetGrassLoadCreate`` efectivo de GCH en el clon; ``None`` sin GCH.
        modlist_bytes: Captura link-safe del ``modlist.txt`` del clon sobre la que se verificó I-2.
        modlist_digest: SHA-256 de la sección ``modlist.txt`` con el framing canónico del fingerprint v2.
        mundos_forzados: ``ForceGrassWorlds`` efectivo (GCH les saca ``No Grass`` también al generar).
        mundos_apagados: ``ForceNoGrassWorlds`` efectivo (GCH se lo pone: NGIO los saltea).
    """

    perfil_origen: str
    perfil_clon: str
    mods_excluidos: tuple[str, ...]
    proveedores: tuple[ProveedorClasificado, ...]
    gch_habilitado: bool
    set_grass_load_create: int | None
    modlist_bytes: bytes | None = None
    modlist_digest: str = ""
    mundos_forzados: tuple[str, ...] = ()
    mundos_apagados: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        no_permitidos = [p for p in self.proveedores if p.veredicto is not VeredictoI2.PERMITIDO]
        if no_permitidos:
            raise ValueError(
                "EvidenciaI2 inválida: el clon conserva proveedores de grass/ fuera del overwrite (I-2): "
                + ", ".join(f"{p.origen}:{p.mod or p.ruta}" for p in no_permitidos)
            )
        if self.modlist_bytes is not None:
            esperado = digest_seccion_modlist(self.modlist_bytes)
            if self.modlist_digest != esperado:
                raise ValueError("EvidenciaI2 inválida: modlist_digest no coincide con modlist_bytes.")


@dataclass(frozen=True, slots=True)
class EvidenciaI2Autenticada:
    """Evidencia I-2 post-``preparar_modlist_brokered`` vinculada al digest canónico de ``modlist.txt``.

    Es el único testimonio que permite levantar ``ack_usvfs_no_verificado`` en ``NEW`` y ``REBUILD``
    (y siempre junto con ``broker_activo=True`` y re-verificación en el runner antes de cada spawn).
    """

    perfil_origen: str
    perfil_clon: str
    mods_excluidos: tuple[str, ...]
    proveedores: tuple[ProveedorClasificado, ...]
    gch_habilitado: bool
    set_grass_load_create: int | None
    modlist_bytes: bytes
    modlist_digest: str
    broker_activo: bool = False

    def __post_init__(self) -> None:
        if not self.perfil_origen or not self.perfil_clon:
            raise ValueError("EvidenciaI2Autenticada inválida: perfil_origen y perfil_clon son obligatorios.")
        no_permitidos = [p for p in self.proveedores if p.veredicto is not VeredictoI2.PERMITIDO]
        if no_permitidos:
            raise ValueError(
                "EvidenciaI2Autenticada inválida: el clon conserva proveedores de grass/ fuera del overwrite (I-2): "
                + ", ".join(f"{p.origen}:{p.mod or p.ruta}" for p in no_permitidos)
            )
        if not isinstance(self.modlist_bytes, bytes):
            raise ValueError("EvidenciaI2Autenticada inválida: modlist_bytes debe ser bytes.")
        esperado = digest_seccion_modlist(self.modlist_bytes)
        if self.modlist_digest != esperado:
            raise ValueError("EvidenciaI2Autenticada inválida: modlist_digest no coincide con modlist_bytes.")
        parsear_modlist_bytes(self.modlist_bytes)


class GrassProfileManager:
    """Clona un perfil MO2 dedicado y le arma el mod de config del precache.

    Args:
        mo2_root: Raíz de la instancia portable de MO2 (compatibilidad legacy).
        path_validator: Sandbox de rutas (todas las escrituras se validan).
        install_root: Directorio de instalación de MO2 (ModOrganizer.exe).
        data_root: Directorio de datos de la instancia (profiles/, overwrite/).
        mods_dir: Directorio donde residen los mods instalados.
        source_profile: Perfil a clonar (default ``"Default"``).
        clone_profile: Nombre del perfil dedicado (default
            ``"SkyClaw-GrassCache"``).
        config_mod_name: Nombre del mod de configuración (default
            ``"SkyClaw - Grass Precache Config"``).
        controller: :class:`MO2Controller` inyectable (default: uno nuevo sobre
            raíces / ``path_validator``).
        ini_editor: :class:`IniEditor` inyectable (default: uno nuevo).
    """

    def __init__(
        self,
        mo2_root: pathlib.Path | None = None,
        path_validator: PathValidator | None = None,
        *,
        install_root: pathlib.Path | None = None,
        data_root: pathlib.Path | None = None,
        mods_dir: pathlib.Path | None = None,
        source_profile: str = "Default",
        clone_profile: str = _DEFAULT_CLONE_PROFILE,
        config_mod_name: str = _DEFAULT_CONFIG_MOD,
        controller: MO2Controller | None = None,
        ini_editor: IniEditor | None = None,
    ) -> None:
        assert_safe_component(source_profile, field="source_profile")
        assert_safe_component(clone_profile, field="clone_profile")
        assert_safe_component(config_mod_name, field="config_mod_name")

        if path_validator is None:
            raise ValueError("path_validator es obligatorio")

        if controller is not None:
            if install_root is not None and install_root.resolve() != controller.install_root.resolve():
                raise ValueError(
                    f"install_root explícito ({install_root}) diverge del controller provisto ({controller.install_root})"
                )
            if data_root is not None and data_root.resolve() != controller.data_root.resolve():
                raise ValueError(
                    f"data_root explícito ({data_root}) diverge del controller provisto ({controller.data_root})"
                )
            if mods_dir is not None and mods_dir.resolve() != controller.mods_dir.resolve():
                raise ValueError(
                    f"mods_dir explícito ({mods_dir}) diverge del controller provisto ({controller.mods_dir})"
                )
            if mo2_root is not None and mo2_root.resolve() != controller.data_root.resolve():
                raise ValueError(
                    f"mo2_root explícito ({mo2_root}) diverge del controller provisto ({controller.data_root})"
                )
            self._controller = controller
            self._install_root = controller.install_root
            self._data_root = controller.data_root
            self._mods_dir = controller.mods_dir
        else:
            tiene_alguno_explicito = install_root is not None or data_root is not None or mods_dir is not None
            if tiene_alguno_explicito:
                if install_root is None or data_root is None or mods_dir is None:
                    raise ValueError(
                        "GrassProfileManager en modo explícito exige install_root, data_root y mods_dir completos."
                    )
                if mo2_root is not None and mo2_root.resolve() != data_root.resolve():
                    raise ValueError("mo2_root diverge de data_root explícito")
                self._install_root = install_root.resolve()
                self._data_root = data_root.resolve()
                self._mods_dir = mods_dir.resolve()
                self._controller = MO2Controller(
                    install_root=self._install_root,
                    data_root=self._data_root,
                    mods_dir=self._mods_dir,
                    path_validator=path_validator,
                )
            else:
                if mo2_root is None:
                    raise ValueError(
                        "GrassProfileManager exige install_root, data_root y mods_dir, o mo2_root + path_validator."
                    )
                resolved_legacy = mo2_root.resolve()
                self._install_root = resolved_legacy
                self._data_root = resolved_legacy
                self._controller = MO2Controller(resolved_legacy, path_validator)
                self._mods_dir = self._controller.mods_dir

        self._root = self._data_root
        self._validator = path_validator
        self._source_profile = source_profile
        self._clone_profile = clone_profile
        self._config_mod_name = config_mod_name
        self._ini = ini_editor or IniEditor()

    @property
    def install_root(self) -> pathlib.Path:
        """Ruta de instalación de MO2 (donde reside ModOrganizer.exe)."""
        return self._install_root

    @property
    def data_root(self) -> pathlib.Path:
        """Ruta de datos de la instancia MO2 (donde residen profiles/ y overwrite/)."""
        return self._data_root

    @property
    def mods_dir(self) -> pathlib.Path:
        """Directorio donde residen los mods instalados."""
        return self._mods_dir

    @property
    def root(self) -> pathlib.Path:
        """Alias legacy para la raíz de datos."""
        return self._data_root

    @property
    def source_profile(self) -> str:
        """Perfil MO2 de ORIGEN (el que se clona).

        Es la identidad del perfil del usuario, distinta del ``clone_profile``
        —que es constante (``SkyClaw-GrassCache``) y sirve para LANZAR—. La
        evidencia de progreso del precache se ata a ESTE nombre: dos perfiles de
        origen distintos sobre la misma instalación MO2 comparten
        ``overwrite/Grass`` y el mismo clon, así que sin esta identidad el
        progreso de uno se restauraría en el otro.
        """
        return self._source_profile

    @property
    def clone_profile(self) -> str:
        """Nombre del perfil dedicado (para lanzar el juego en Fase C)."""
        return self._clone_profile

    @property
    def config_mod_path(self) -> pathlib.Path:
        """Destino del mod temporal que el ritual debe reservar antes de crear."""
        return self._mods_dir / self._config_mod_name

    # ------------------------------------------------------------------
    # create_clone_profile
    # ------------------------------------------------------------------

    async def create_clone_profile(self) -> pathlib.Path:
        """Clona el perfil real a ``profiles/<clone_profile>`` byte-fiel.

        Copia byte-idéntico (BOM/CRLF intactos, ``copy2``) todo el árbol del
        perfil de origen. Rechaza symlinks (fail-closed) antes de copiar nada.

        Returns:
            Ruta del perfil clonado.

        Raises:
            ProfileNotFoundError: Si el perfil de origen no existe.
            GrassProfileError: Si el clon ya existe (fail-closed: no se pisa un
                ritual en curso; usar ``teardown`` primero).
            SandboxSymlinkError: Si el árbol de origen contiene symlinks.
        """
        source = self._validator.validate(self._data_root / "profiles" / self._source_profile, strict_symlink=False)
        dest = self._validator.validate(self._data_root / "profiles" / self._clone_profile, strict_symlink=False)
        return await asyncio.to_thread(self._clone_sync, source, dest)

    def _clone_sync(self, source: pathlib.Path, dest: pathlib.Path) -> pathlib.Path:
        if not source.is_dir():
            raise ProfileNotFoundError(f"El perfil de origen '{self._source_profile}' no existe en {source}.")
        if dest.exists():
            raise GrassProfileError(
                f"El perfil clon '{self._clone_profile}' ya existe en {dest}: "
                "corré teardown() antes de reclonar (no se pisa un ritual en curso)."
            )
        _reject_symlinks(source)
        # copy2 preserva bytes (y mtime): el modlist/plugins/INIs quedan
        # byte-idénticos, BOM UTF-8 y CRLF incluidos.
        shutil.copytree(source, dest, copy_function=shutil.copy2)
        logger.info("Perfil '%s' clonado a '%s' en %s", self._source_profile, self._clone_profile, dest)
        return dest

    # ------------------------------------------------------------------
    # excluir_proveedores_de_grass (PR-D, invariante I-2)
    # ------------------------------------------------------------------

    async def excluir_proveedores_de_grass(self, *, game_path: pathlib.Path | None) -> EvidenciaI2:
        """Deja el ``grass/`` del clon igual al ``overwrite`` y lo demuestra.

        1. Clasifica (tabla I-2) los proveedores de ``grass/`` del clon. Si hay alguno ``bloqueante``
           (otro perfil, híbrido, enlace, ilegible, ``Data/Grass`` físico) falla ANTES de tocar nada.
        2. Apaga los ``excluibles`` (el mod de caché del perfil y los mods solo-caché) **solo en el
           clon**, por el embudo de ``MO2Controller``. El perfil y los mods del usuario no se tocan.
        3. Re-clasifica: un apagado que no escribió (trampa #12) o un proveedor nuevo no pasan.
        4. Con el ``grass/`` ya limpio, si GCH participa exige que su INI efectivo genere
           (``SetGrassLoadCreate=1``). Va DESPUÉS de excluir: el mod de caché trae ``0`` (modo tolerante
           para JUGAR) y, visible, ganaría el overlay.

        Tiene que correr antes de ``build_config_mod``: con el mod de caché visible, el mod de config
        heredaba la copia congelada de su ``GrassControl.ini`` en vez de las claves actuales del usuario.

        Args:
            game_path: Raíz del juego (su ``Data/Grass`` físico también lo vería NGIO).

        Returns:
            La :class:`EvidenciaI2` del clon.

        Raises:
            GrassProfileError: Clon inexistente, proveedor bloqueante, re-verificación fallida o GCH que
                no genera con ese INI. El mensaje es accionable.
        """
        clon = self._data_root / "profiles" / self._clone_profile
        if not clon.is_dir():
            raise GrassProfileError(
                f"El perfil clon '{self._clone_profile}' no existe: llamá create_clone_profile() primero."
            )
        modlist_clon = clon / "modlist.txt"
        try:
            bytes_pre = await asyncio.to_thread(capturar_modlist_bytes_seguro, modlist_clon)
        except (VfsAttestationError, OSError) as exc:
            raise GrassProfileError(
                f"No se puede generar la caché de pasto: no pude autenticar '{modlist_clon}' ({exc})."
            ) from exc
        proveedores = await asyncio.to_thread(self._clasificar_clon, modlist_clon, game_path, bytes_pre)
        bloqueantes = [p for p in proveedores if p.veredicto is VeredictoI2.BLOQUEANTE]
        if bloqueantes:
            raise GrassProfileError(
                "No se puede generar la caché de pasto: " + " ".join(p.mensaje for p in bloqueantes)
            )
        excluidos = tuple(p.mod for p in proveedores if p.veredicto is VeredictoI2.EXCLUIBLE and p.mod is not None)
        if excluidos:
            await self.disable_conflicting_mods(excluidos)
            logger.info("Clon '%s': proveedores de grass/ apagados solo en el clon: %s", self._clone_profile, excluidos)

        try:
            bytes_post = await asyncio.to_thread(capturar_modlist_bytes_seguro, modlist_clon)
        except (VfsAttestationError, OSError) as exc:
            raise GrassProfileError(
                f"No se pudo re-capturar '{modlist_clon}' después de excluir proveedores ({exc})."
            ) from exc
        restantes = await asyncio.to_thread(self._clasificar_clon, modlist_clon, game_path, bytes_post)
        sobrantes = [p for p in restantes if p.veredicto is not VeredictoI2.PERMITIDO]
        if sobrantes:
            raise GrassProfileError(
                "El clon sigue viendo proveedores de grass/ además del overwrite después de apagarlos: "
                + "; ".join(f"{p.mod or p.ruta} ({p.clase.value})" for p in sobrantes)
                + ". No se genera: NGIO podría borrar esa caché."
            )

        gch = await asyncio.to_thread(self._gch_del_clon, modlist_clon, game_path, modlist_bytes=bytes_post)
        return EvidenciaI2(
            perfil_origen=self._source_profile,
            perfil_clon=self._clone_profile,
            mods_excluidos=excluidos,
            proveedores=restantes,
            gch_habilitado=gch is not None,
            set_grass_load_create=gch.set_grass_load_create if gch is not None else None,
            modlist_bytes=bytes_post,
            modlist_digest=digest_seccion_modlist(bytes_post),
            mundos_forzados=gch.force_grass_worlds if gch is not None else (),
            mundos_apagados=gch.force_no_grass_worlds if gch is not None else (),
        )

    async def autenticar_evidencia_i2(
        self,
        *,
        evidencia: EvidenciaI2,
        game_path: pathlib.Path | None,
        broker_activo: bool,
    ) -> EvidenciaI2Autenticada:
        """Re-captura link-safe el ``modlist.txt`` final (post-brokered) y re-verifica I-2 sobre esos bytes."""
        if evidencia.perfil_origen != self._source_profile or evidencia.perfil_clon != self._clone_profile:
            raise GrassProfileError(
                f"La evidencia I-2 pertenece a '{evidencia.perfil_origen}'/'{evidencia.perfil_clon}', "
                f"no a '{self._source_profile}'/'{self._clone_profile}'."
            )
        clon = self._data_root / "profiles" / self._clone_profile
        if not clon.is_dir():
            raise GrassProfileError(
                f"El perfil clon '{self._clone_profile}' no existe: llamá create_clone_profile() primero."
            )
        modlist_clon = clon / "modlist.txt"
        try:
            bytes_final = await asyncio.to_thread(capturar_modlist_bytes_seguro, modlist_clon)
        except (VfsAttestationError, OSError) as exc:
            raise GrassProfileError(
                f"No pude autenticar '{modlist_clon}' después de preparar el modlist brokered ({exc})."
            ) from exc
        restantes = await asyncio.to_thread(self._clasificar_clon, modlist_clon, game_path, bytes_final)
        sobrantes = [p for p in restantes if p.veredicto is not VeredictoI2.PERMITIDO]
        if sobrantes:
            raise GrassProfileError(
                "Tras preparar el modlist brokered el clon conserva proveedores de grass/ fuera del overwrite: "
                + "; ".join(f"{p.mod or p.ruta} ({p.clase.value})" for p in sobrantes)
                + ". No se genera: NGIO podría borrar esa caché."
            )
        gch = await asyncio.to_thread(self._gch_del_clon, modlist_clon, game_path, modlist_bytes=bytes_final)
        return EvidenciaI2Autenticada(
            perfil_origen=evidencia.perfil_origen,
            perfil_clon=evidencia.perfil_clon,
            mods_excluidos=evidencia.mods_excluidos,
            proveedores=restantes,
            gch_habilitado=gch is not None,
            set_grass_load_create=gch.set_grass_load_create if gch is not None else None,
            modlist_bytes=bytes_final,
            modlist_digest=digest_seccion_modlist(bytes_final),
            broker_activo=broker_activo,
        )

    def _clasificar_clon(
        self,
        modlist_clon: pathlib.Path,
        game_path: pathlib.Path | None,
        modlist_bytes: bytes | None | object = _SIN_MODLIST_OVERLAY,
    ) -> tuple[ProveedorClasificado, ...]:
        return clasificar_proveedores_de_grass(
            perfil=self._source_profile,
            modlist_txt=modlist_clon,
            mods_dir=self._mods_dir,
            overwrite_dir=self._data_root / "overwrite",
            game_path=game_path,
            modlist_bytes=modlist_bytes,
        )

    def _gch_del_clon(
        self,
        modlist_clon: pathlib.Path,
        game_path: pathlib.Path | None,
        *,
        modlist_bytes: bytes | None = None,
    ) -> GchConfig | None:
        """Configuración efectiva de GCH en el clon; ``None`` si no participa. Falla cerrado si no genera."""
        try:
            captura = modlist_bytes if modlist_bytes is not None else capturar_modlist_bytes_seguro(modlist_clon)
            activos_clon = parsear_modlist_bytes(captura)
            lineas_activas = [f"+{nombre}" for nombre in activos_clon]
            fisicas = capas_gch_fisicas(self._data_root, game_path)
            if not mods_habilitados_con_gch(lineas_activas, self._mods_dir) and not fisicas:
                return None
            ini = ganador_del_overlay(
                GCH_INI_REL,
                modlist_txt=modlist_clon,
                mods_dir=self._mods_dir,
                overwrite_dir=self._data_root / "overwrite",
                game_path=game_path,
                modlist_bytes=captura,
            )
            config = leer_gch_ini(ini) if ini is not None else None
            # Sin INI, GCH usa sus defaults EN CÓDIGO (``SetGrassLoadCreate=0``), no el ``1`` del zip.
            valor = config.set_grass_load_create if config is not None else 0
        except (OSError, UnicodeError, GchIniError, VfsAttestationError) as exc:
            raise GrassProfileError(
                f"No pude leer el GrassCacheHelperNG.ini efectivo del clon ({exc}): sin saber si GCH genera "
                "(SetGrassLoadCreate=1) no se arranca. Revisá ese INI en el mod de Grass Cache Helper NG."
            ) from exc
        if config is None or valor != _SET_GRASS_LOAD_CREATE_DE_GENERACION:
            origen = f"'{ini}'" if ini is not None else "ningún mod (GCH usa su default en código, 0)"
            raise GrassProfileError(
                f"Grass Cache Helper NG está habilitado y su INI efectivo ({origen}) tiene SetGrassLoadCreate="
                f"{valor}: con ese valor GCH no prepara el juego para generar la caché. Poné "
                "'SetGrassLoadCreate = 1' en el GrassCacheHelperNG.ini del mod de Grass Cache Helper NG (o "
                "quitá el que haya en overwrite) y volvé a intentar; la caché publicada sigue usando 0."
            )
        return config

    # ------------------------------------------------------------------
    # build_config_mod
    # ------------------------------------------------------------------

    async def _grasscontrol_del_clon(self) -> GrassControlConfig | None:
        """El ``GrassControl.ini`` que el mod de config va a conservar (ver ``build_config_mod``)."""
        modlist_clon = self._data_root / "profiles" / self._clone_profile / "modlist.txt"
        if not modlist_clon.is_file():
            return None
        try:
            return await asyncio.to_thread(
                leer_grasscontrol_efectivo,
                modlist_clon,
                self._mods_dir,
                overwrite_dir=self._data_root / "overwrite",
                excluir_mods=(self._config_mod_name,),
            )
        except (GrassIniError, OSError, VfsAttestationError) as exc:
            raise GrassProfileError(
                f"No se pudo leer el GrassControl.ini efectivo del perfil clon '{self._clone_profile}': {exc}"
            ) from exc

    async def mundos_salteados_por_ngio(self) -> tuple[str, ...]:
        """``Skip-pregenerate-world-spaces`` efectivo (el de fábrica si no hay INI): mundos que no hay que pedir.

        No alcanza con dejar la lista en el INI: con ``Only-pregenerate-world-spaces`` puesta, NGIO 2.3 la ignora.
        """
        efectivo = await self._grasscontrol_del_clon()
        return (efectivo or parsear_grasscontrol_ini("")).skip_pregenerate_world_spaces

    async def build_config_mod(
        self,
        worldspaces: Sequence[str],
        *,
        params: Mapping[str, str] | None = None,
        existing_grasscontrol: GrassControlConfig | None = None,
    ) -> pathlib.Path:
        """Crea el mod de config en staging limpio (sin ``.bak``) y lo habilita en el clon.

        Escribe ``SKSE/Plugins/GrassControl.ini`` (catálogo completo NGIO-NG 2.3.1 +
        ``Only-pregenerate-world-spaces`` con los worldspaces de Fase A entre comillas
        dobles, separados por ``;``), ``SKSE/Plugins/SSEDisplayTweaks.ini`` (resolución
        marginal) y ``meta.ini`` dentro de un directorio de staging temporal. Antes de
        promover el staging y de tocar ``modlist.txt``, valida vía el gate de sombra
        compartido (:func:`verificar_sin_sombra_en_overwrite`) que ``overwrite`` no
        contenga bytes diferentes ni enlaces/reparse points. Solo entonces promueve el
        staging al destino y habilita el mod con máxima prioridad entre mods regulares.

        Args:
            worldspaces: EditorIDs de los worldspaces con pasto (Fase A).
            params: Overrides/extras de ``GrassControl.ini`` (pisan defaults y valores
                conservados, y agregan claves nuevas).
            existing_grasscontrol: Configuración efectiva del usuario; se conserva entera salvo
                ``CLAVES_DE_SKYCLAW`` y el cartel del raycast, que generando nadie puede cerrar.

        Returns:
            Ruta del directorio del mod creado.

        Raises:
            GrassProfileError: Si el clon todavía no existe, ``overwrite`` contiene
                bytes distintos o no se puede inspeccionar con seguridad, o el destino
                es un enlace/junction.
        """
        clon = self._data_root / "profiles" / self._clone_profile
        if not clon.is_dir():
            raise GrassProfileError(
                f"El perfil clon '{self._clone_profile}' no existe: llamá create_clone_profile() primero."
            )
        # Fail-closed si el destino ya existe como symlink/junction: validate()
        # resuelve el enlace y borraría/reemplazaría el TARGET ajeno.
        raw_mod_dir = self.config_mod_path
        await self._assert_not_link(raw_mod_dir)
        mod_dir = self._validator.validate(raw_mod_dir, strict_symlink=False)

        efectivo = existing_grasscontrol
        if efectivo is None:
            efectivo = await self._grasscontrol_del_clon()

        grass_values = construir_valores_grasscontrol(
            existente=efectivo,
            worldspaces=worldspaces,
            desatendido=True,
            overrides=params,
        )
        ajenas = efectivo.ajenas if efectivo is not None else ()

        staging_dir = mod_dir.parent / f".{mod_dir.name}.{uuid.uuid4().hex}.staging"
        try:
            await asyncio.to_thread(self._build_staging_sync, staging_dir, grass_values, ajenas)
            # ``overwrite`` está por encima de los mods regulares. Validar ambos
            # outputs desde el staging antes de promover el mod y antes de tocar
            # ``modlist.txt``.
            await asyncio.to_thread(self._verify_overwrite_compatibility, staging_dir)
            await self._assert_not_link(raw_mod_dir)
            await asyncio.to_thread(self._promote_staging_sync, staging_dir, mod_dir)
            # Re-verificar el gate de sombra sobre el mod ya promovido antes de habilitarlo
            # en ``modlist.txt`` (cierra la ventana TOCTOU si otro proceso mutó ``overwrite``).
            await asyncio.to_thread(self._verify_overwrite_compatibility, mod_dir)
        finally:
            if staging_dir.exists():
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(_rmtree_force, staging_dir)

        await self._controller.add_mod_to_modlist(
            self._config_mod_name,
            profile=self._clone_profile,
            highest_priority=True,
        )
        logger.info("Mod de config '%s' creado en %s y habilitado en el clon", self._config_mod_name, mod_dir)
        return mod_dir

    async def _assert_not_link(self, raw_mod_dir: pathlib.Path) -> None:
        try:
            tipo_de_enlace = await asyncio.to_thread(link_kind_or_raise_with_retry, raw_mod_dir)
        except OSError as exc:
            raise GrassProfileError(f"No se pudo inspeccionar el mod de config '{raw_mod_dir}': {exc}") from exc
        if tipo_de_enlace is not None:
            raise GrassProfileError(
                f"El mod de config '{self._config_mod_name}' ya existe como enlace "
                f"({tipo_de_enlace}, {raw_mod_dir}): fail-closed para no borrar el árbol al que apunta."
            )

    def _build_staging_sync(
        self, staging_dir: pathlib.Path, grass_values: Mapping[str, str], ajenas: tuple[tuple[str, str, str], ...]
    ) -> None:
        """Arma el mod de config en un directorio de staging limpio, sin ``.bak``."""
        (staging_dir / "SKSE" / "Plugins").mkdir(parents=True)
        self._write_meta_ini(staging_dir)
        escribir_grasscontrol_ini(staging_dir / _GRASSCONTROL_REL, grass_values, ajenas=ajenas)
        self._write_ssedisplaytweaks_sync(staging_dir)

    def _promote_staging_sync(self, staging_dir: pathlib.Path, mod_dir: pathlib.Path) -> None:
        """Promueve *staging_dir* a *mod_dir* en el mismo volumen (idempotente y seguro en Windows)."""
        respaldo_previo: pathlib.Path | None = None
        if mod_dir.exists():
            respaldo_previo = mod_dir.parent / f".{mod_dir.name}.{uuid.uuid4().hex}.old"
            os.rename(mod_dir, respaldo_previo)
        try:
            os.rename(staging_dir, mod_dir)
        except OSError:
            if respaldo_previo is not None and respaldo_previo.exists() and not mod_dir.exists():
                with contextlib.suppress(OSError):
                    os.rename(respaldo_previo, mod_dir)
            raise
        if respaldo_previo is not None and respaldo_previo.exists():
            with contextlib.suppress(OSError):
                _rmtree_force(respaldo_previo)

    def _write_meta_ini(self, mod_dir: pathlib.Path) -> None:
        config = configparser.ConfigParser()
        config["General"] = {
            "modid": "0",
            "version": "1.0.0",
            "name": self._config_mod_name,
            "comments": "Generado por Sky-Claw para el precache de grass (NGIO).",
        }
        with (mod_dir / "meta.ini").open("w", encoding="utf-8") as fh:
            config.write(fh)

    def _write_ssedisplaytweaks_sync(self, mod_dir: pathlib.Path) -> None:
        lineas: list[str] = []
        for section, entries in _DEFAULT_SSEDISPLAYTWEAKS.items():
            lineas.append(f"[{section}]")
            for key, value in entries.items():
                lineas.append(f"{key}={value}")
        datos = ("\r\n".join(lineas) + "\r\n").encode("utf-8")
        escribir_archivo_atomico(mod_dir / _SSEDISPLAYTWEAKS_REL, datos)

    def _verify_overwrite_compatibility(self, mod_dir: pathlib.Path) -> None:
        """Delega en el gate de sombra compartido (invariante I-3)."""
        read_hook = None if _read_file_bytes_link_safe is _ORIGINAL_READ_BYTES else _read_file_bytes_link_safe
        inspect_hook = (
            None
            if link_kind_and_identity_or_raise_with_retry is _ORIGINAL_INSPECT_LINK
            else link_kind_and_identity_or_raise_with_retry
        )
        try:
            verificar_sin_sombra_en_overwrite(
                self._data_root,
                mod_dir,
                (_GRASSCONTROL_REL, _SSEDISPLAYTWEAKS_REL),
                _read_file_bytes=read_hook,
                _inspect_link=inspect_hook,
            )
        except SombraEnOverwriteError as exc:
            raise GrassProfileError(str(exc)) from exc

    # ------------------------------------------------------------------
    # disable_conflicting_mods
    # ------------------------------------------------------------------

    async def disable_conflicting_mods(self, mod_names: Sequence[str]) -> None:
        """Desactiva *mod_names* **solo** en el clon (el perfil real no se toca).

        Raises:
            GrassProfileError: Si el clon todavía no existe (fail-closed).
        """
        if not (self._data_root / "profiles" / self._clone_profile).is_dir():
            raise GrassProfileError(
                f"El perfil clon '{self._clone_profile}' no existe: llamá create_clone_profile() primero."
            )
        for mod_name in mod_names:
            await self._controller.toggle_mod_in_modlist(mod_name, profile=self._clone_profile, enable=False)

    # ------------------------------------------------------------------
    # teardown
    # ------------------------------------------------------------------

    async def teardown(self, *, incluir_config_mod: bool = True) -> list[pathlib.Path]:
        """Borra el perfil clon y (opcionalmente) el mod de config (idempotente).

        Es el rollback de la Fase B: como el ritual jamás tocó el perfil real,
        deshacer todo es simplemente eliminar el clon y el mod. No falla si
        alguno (o ambos) no existen.

        ``incluir_config_mod=False`` se usa en Fase A (PR-I), que solo crea el
        perfil clonado y jamás debe borrar un mod de configuración preexistente.

        ``_rmtree_force`` LANZA si un borrado no completa (p.ej. un SkyrimSE
        huérfano mantiene un handle abierto en Windows), así que cada objetivo
        se intenta por separado — un fallo en el clon no impide intentar el mod
        (análisis hostil §1.6) — y se devuelven los paths que no se pudieron
        borrar para que el caller los exponga en vez de tragarlos.

        **Fail-closed ante un objetivo enlazado**, igual que ``build_config_mod``
        (:meth:`create_config_mod`): los dos objetivos cuelgan del árbol MO2 del
        usuario, y ``mods/<config_mod>`` es LITERALMENTE la misma ruta que aquel
        método ya protege. Tener el guard sólo en el camino de creación y no en
        el de borrado era la asimetría entre hermanos dentro de un mismo archivo
        que este repo nombra como su defecto #1. Un enlace se reporta como
        fallido —no se toca— para que el operador decida.

        Returns:
            Lista de rutas que NO se pudieron eliminar (vacía en éxito total).
        """
        objetivos = [self._data_root / "profiles" / self._clone_profile]
        if incluir_config_mod:
            objetivos.append(self.config_mod_path)
        fallidos: list[pathlib.Path] = []
        for objetivo in objetivos:
            try:
                tipo_de_enlace = await asyncio.to_thread(link_kind_or_raise_with_retry, objetivo)
            except OSError as exc:
                logger.warning("Teardown del ritual grass: no se pudo inspeccionar '%s': %s", objetivo, exc)
                fallidos.append(objetivo)
                continue
            if tipo_de_enlace is not None:
                logger.warning(
                    "Teardown del ritual grass: '%s' es un enlace (%s) y NO se borra — "
                    "hacerlo destruiría el árbol al que apunta. Quitalo a mano si corresponde.",
                    objetivo,
                    tipo_de_enlace,
                )
                fallidos.append(objetivo)
                continue
            try:
                await asyncio.to_thread(_rmtree_force, objetivo)
            except Exception:  # noqa: BLE001 — un objetivo trabado no debe frenar al otro
                logger.warning("Teardown del ritual grass: no se pudo borrar %s", objetivo, exc_info=True)
                fallidos.append(objetivo)
        if not fallidos:
            logger.info(
                "Teardown del ritual grass: clon '%s' y mod '%s' eliminados",
                self._clone_profile,
                self._config_mod_name,
            )
        return fallidos


def _reject_symlinks(root: pathlib.Path) -> None:
    """Corta con :class:`SandboxSymlinkError` si hay symlinks bajo ``root``.

    Misma política que ``ProfileSandbox``: un symlink podría sacar la copia
    fuera del árbol MO2 (leer o escribir contenido externo).
    """
    for p in root.rglob("*"):
        if p.is_symlink():
            raise SandboxSymlinkError(
                f"Symlink detectado en el perfil a clonar: {p}. No se sigue (podría apuntar fuera del árbol)."
            )


__all__ = ["EvidenciaI2", "EvidenciaI2Autenticada", "GrassProfileError", "GrassProfileManager"]
