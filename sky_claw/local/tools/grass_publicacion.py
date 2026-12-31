"""Publicación P4 del caché de pasto en un mod por perfil (PR-K de Grass Cache).

Plan: ``docs/design/plans/2026-12-06-grass-cache-ngio-gch.md``, fila **K**. La mecánica de journal,
backup y recuperación es la de :mod:`publicacion_de_mod` (PR-J), con un
:class:`~sky_claw.local.tools.publicacion_de_mod.PerfilDePublicacion` **por perfil de MO2**.

**La propiedad, enunciada sobre el mecanismo:** *lo que se publica en* ``mods/`` *es exactamente el
caché que una corrida certificó, y el mod previo sólo se aparta, se restaura o se descarta con el
journal probando dónde está.*

- **Certificado (D-K1).** ``generate`` deja, sólo cuando la corrida certificó, el manifiesto v1 de
  PR-H (huella + SHA-256 de cada ``.cgid``) en ``<padre de mods>/.skyclaw/grass/certificados/``
  (:func:`escribir_certificado`). :func:`publicar_grass_cache` exige que ``overwrite/Grass`` sea
  idéntico a ese manifiesto, y el SHA de la COPIA manda: un ``.cgid`` cambiado entre la verificación y
  la copia aborta antes de tocar ``mods/``.
- **Un mod por perfil (D-K5).** ``SkyClaw - Grass Cache [<P>]``. El nombre de ``P`` se valida contra
  las reglas de Windows y la ruta más larga que se va a crear (staging, backup o mod) tiene que
  entrar en ``MAX_PATH``.
- **Journal por perfil (D-K3).** Prefijo ``grass-<hash16>-`` con el hash de ``casefold()`` del
  perfil: ``Default`` y ``DEFAULT`` son la misma carpeta en NTFS. La recuperación arma los perfiles
  desde ``profiles/`` y deja en HOLD, sin tocarlo, todo ``grass-*`` que no corresponda a uno.
- **Bajo los locks (guardarraíl 1).** Procesos (MO2 y juego cerrados, D2 de F0-E6), journal pendiente,
  certificado y ``overwrite/Grass`` se comprueban DENTRO de ``grass-cache`` → ``load-order`` (el mismo
  orden que el ritual: no hay deadlock), y recién después se arma el staging.
- **Fuera del event loop (guardarraíl 2).** Inventario, SHA-256 y copia corren en hilos
  (``asyncio.to_thread`` / ``mutar_hasta_terminal``): el auto-renew de la lease no se frena.

**Alcance (D-K4, ampliado por PR-L/D-L3):** se publican ``grass/**/*.cgid``, ``skyclaw_grass_manifest.json``
y, SÓLO cuando los pasa la activación, los dos INIs de consumo (``GrassControl.ini``/``GrassCacheHelperNG.ini``)
dentro del mod en ``SKSE/Plugins``, validados con el gate de sombra compartido. Este módulo nunca escribe
``modlist.txt`` ni aparta ``overwrite/Grass``: eso es de ``grass_activacion``, que llama a
:func:`_publicar_bajo_locks` con los locks ``grass-cache`` → ``load-order`` ya tomados (sin anidarlos).
La entrada pública :func:`publicar_grass_cache` sigue publicando sin INIs y deja el mod deshabilitado.

**Reserva de load-order (D-L5):** con el journal de publicación abierto, ``ROLLBACK_PENDIENTE`` y
``LEASE_PERDIDA`` NO acreditan el cierre (:func:`cierre_acreditable`): la reserva durable queda retenida
y el mensaje nombra el comando para liberarla después de resolver el journal.

**Limitaciones declaradas (🟡):**

- La huella que se certifica cubre plugins y orden, el ``GrassControl.ini`` con el que se generó y el
  alcance W. Los SHA de las DLL y la sección ``[Grass]`` efectiva quedan vacíos hasta que PR-L sume su
  lector: una huella incompleta sólo puede hacer que PR-L declare la caché *obsoleta*, nunca fresca.
- Si el operador habilita el mod a mano y regenera antes de PR-D, NGIO en modo NEW puede borrar los
  ``.cgid`` publicados a través de USVFS. La guarda es de ``generate`` (PR-D), no de la publicación.
- La detección de MO2 abierto es por nombre de proceso: no distingue instancias.

PR-K no expone la publicación en ninguna superficie (eso es PR-M): ``tests/test_grass_publicacion.py``
congela sus call sites productivos.
"""

from __future__ import annotations

import asyncio
import enum
import functools
import hashlib
import json
import logging
import os
import pathlib
import re
import secrets
import stat
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import psutil

from sky_claw.app.db.load_order_coordination import LoadOrderCoordination
from sky_claw.app.db.locks import LockAcquisitionError, LockError, SnapshotTransactionLock
from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.app.security.links import link_kind_or_raise, rmtree_link_aware
from sky_claw.config import SystemPaths
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness, _check_process_liveness
from sky_claw.local.loot.outcome import parse_load_order_bytes
from sky_claw.local.mo2.ganadores import _coincidencias_de_mod
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods
from sky_claw.local.tools import publicacion_de_mod as generico
from sky_claw.local.tools._dir_rollback import DirectoryRollback, completar_hasta_terminal, mutar_hasta_terminal
from sky_claw.local.tools.bodyslide_journal import (
    AUSENTE,
    AlmacenDeJournal,
    InformeDeRecuperacion,
    JournalError,
    SalidaDelPendiente,
    Veredicto,
    _escribir_y_sincronizar,
    _reemplazar_atomico,
    _tipo_de_enlace,
)
from sky_claw.local.tools.grass_ini import (
    GrassIniError,
    SombraEnOverwriteError,
    leer_grasscontrol_efectivo,
    verificar_sin_sombra_en_overwrite,
)
from sky_claw.local.tools.grass_manifiesto import (
    NOMBRE_MANIFIESTO_GRASS,
    ManifiestoGrass,
    ManifiestoGrassError,
    calcular_huella_grass,
    construir_manifiesto_grass,
    deserializar_manifiesto_grass,
    inventariar_cgid,
    serializar_manifiesto_grass,
    verificar_directorio_contra_manifiesto,
)

__all__ = [
    "AGENT_ID",
    "DESENLACES_QUE_RETIENEN_LA_RESERVA",
    "INIS_DEL_MOD",
    "MAX_PATH",
    "PROCESOS_QUE_BLOQUEAN",
    "RECURSO",
    "CertificadoGrass",
    "CertificadoGrassError",
    "EstadoDelJournal",
    "EstadoPublicacionGrass",
    "RechazoDePublicacionError",
    "almacen_de_grass",
    "capturar_manifiesto",
    "cierre_acreditable",
    "escribir_certificado",
    "hash_de_perfil",
    "journals_de_grass",
    "leer_certificado",
    "leer_manifiesto_del_mod",
    "listar_procesos",
    "nombre_del_mod",
    "perfil_de_publicacion",
    "publicar_grass_cache",
    "raiz_de_grass",
    "recuperar_publicaciones_grass",
    "resolver_perfil",
    "ruta_del_certificado",
    "rutas_a_crear",
    "validar_nombre_de_perfil",
]

logger = logging.getLogger("SkyClaw.GrassPublicacion")

#: Recurso del lock: el mismo que el ritual de generación (``grass_cache_service.GRASS_CACHE_RESOURCE_ID``,
#: igualdad anclada en el test). Publicar y generar nunca corren a la vez.
RECURSO: Final[str] = "grass-cache"
AGENT_ID: Final[str] = "grass-publicacion"
#: ``MAX_PATH`` de Windows incluye el NUL final: la ruta más larga admitida tiene 259 caracteres.
MAX_PATH: Final[int] = 260
#: Tope de un componente de ruta en NTFS.
_MAX_COMPONENTE: Final[int] = 255
#: MO2 abierto pisa ``modlist.txt`` y monta en caliente las carpetas nuevas de ``mods/`` (F0-E6); el
#: juego abierto tiene el caché en uso. Comparación sin mayúsculas.
PROCESOS_QUE_BLOQUEAN: Final[frozenset[str]] = frozenset({"modorganizer.exe", "skyrimse.exe", "skse64_loader.exe"})

_PREFIJO_DEL_MOD: Final[str] = "SkyClaw - Grass Cache ["
_SUFIJO_DEL_MOD: Final[str] = "]"
_NOMBRE_DE_LA_RAIZ: Final[str] = ".skyclaw"
_NOMBRE_DE_GRASS: Final[str] = "grass"
_NOMBRE_DEL_ALMACEN: Final[str] = "grass_publicacion"
_PREFIJO_DE_JOURNAL: Final[str] = "grass-"
_PATRON_DE_JOURNAL: Final = re.compile(r"grass-([0-9a-f]{16})-[0-9a-f]{32}\.json")
_HEX32: Final = re.compile(r"[0-9a-f]{32}")
_SUFIJO_CGID: Final[str] = ".cgid"
_PROHIBIDOS: Final[frozenset[str]] = frozenset('<>:"/\\|?*')
_RESERVADOS: Final[frozenset[str]] = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"{base}{n}" for base in ("COM", "LPT") for n in "123456789¹²³"}
)
_SCHEMA_DEL_CERTIFICADO: Final[int] = 1
_CLAVES_DEL_CERTIFICADO: Final[frozenset[str]] = frozenset(
    {"schema_version", "run_id", "perfil", "manifiesto", "integridad"}
)
#: Un manifiesto de decenas de miles de celdas ocupa unos MB: el tope sólo corta un archivo absurdo.
_MAX_BYTES_DEL_CERTIFICADO: Final[int] = 64 * 1024 * 1024
_O_BINARY: Final[int] = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_BLOQUE: Final[int] = 1024 * 1024
#: PR-L (D-L3): los INIs de consumo viajan DENTRO del mod de caché, en ``SKSE/Plugins``. Vocabulario cerrado.
_PLUGINS_DEL_MOD: Final[tuple[str, str]] = ("SKSE", "Plugins")
INIS_DEL_MOD: Final[frozenset[str]] = frozenset({"GrassControl.ini", "GrassCacheHelperNG.ini"})
_MAX_BYTES_DE_INI: Final[int] = 1024 * 1024


class EstadoPublicacionGrass(enum.StrEnum):
    """Desenlace de una publicación. Vocabulario cerrado (congelado en el test)."""

    PUBLICADA = "PUBLISHED"
    PRECONDICION_FALLIDA = "PRECONDITION_FAILED"
    PROCESOS_ABIERTOS = "PROCESSES_RUNNING"
    SIN_CERTIFICADO = "CERTIFICATE_MISSING"
    CACHE_NO_COINCIDE = "CACHE_MISMATCH"
    LOCK_NO_DISPONIBLE = "LOCK_UNAVAILABLE"
    LEASE_PERDIDA = "HOLD_LEASE_LOST"
    REVERTIDA = "PUBLISH_ROLLED_BACK"
    ROLLBACK_PENDIENTE = "PUBLISH_ROLLBACK_PENDING"
    #: PR-L (D-L3): un INI de consumo distinto en ``overwrite/SKSE/Plugins`` taparía al mod. No se aparta solo.
    INI_SOMBREADO = "INI_SHADOWED"


_E = EstadoPublicacionGrass


class CertificadoGrassError(Exception):
    """El certificado de publicación no se pudo capturar, escribir o leer: se falla cerrado."""


#: Desenlaces que, con el journal todavía en disco, NO acreditan el cierre de ``load-order`` (PR-L, D-L5
#: opción c). Igual que tras una caída del proceso, la reserva durable queda para la recuperación supervisada.
DESENLACES_QUE_RETIENEN_LA_RESERVA: Final[frozenset[str]] = frozenset(
    {EstadoPublicacionGrass.ROLLBACK_PENDIENTE.value, EstadoPublicacionGrass.LEASE_PERDIDA.value}
)


#: Comando exacto de recuperación supervisada de la reserva (``sky_claw/__main__.py``).
COMANDO_LIBERAR_RESERVA: Final[str] = "--mode load-order-cutover --cutover-action reservation-release"
MENSAJE_RESERVA_RETENIDA: Final[str] = (
    "La reserva de load-order queda retenida hasta resolver el journal: consultá el token con "
    "'--mode load-order-cutover --cutover-action reservation-status' y liberala con "
    f"'{COMANDO_LIBERAR_RESERVA}'."
)


@dataclass
class EstadoDelJournal:
    """Si el journal de la publicación quedó en disco. Lo actualiza ``_instalar`` al abrirlo y al cerrarlo."""

    abierto: bool = False


def cierre_acreditable(resultado: dict[str, Any] | None, journal: EstadoDelJournal) -> bool:
    """``False`` si el desenlace retiene la reserva: el journal sigue abierto y la publicación no se confirmó."""
    if resultado is None:
        return False
    return not (journal.abierto and resultado.get("estado") in DESENLACES_QUE_RETIENEN_LA_RESERVA)


class RechazoDePublicacionError(Exception):
    """Una precondición no se cumple: no se mutó nada."""

    def __init__(self, estado: EstadoPublicacionGrass, mensaje: str) -> None:
        super().__init__(mensaje)
        self.estado = estado


class _LeasePerdidaError(Exception):
    pass


async def siguen_las_leases(tx: Any, lo_tx: Any) -> bool:
    """Si las dos leases (``grass-cache`` y ``load-order``) siguen siendo de esta corrida SEGÚN LA BASE.

    La publicación y la activación lo preguntan justo antes de cada efecto: ``lease_lost`` sólo cuenta lo que ya vio
    el latido, que puede tardar minutos. No poder comprobarlo es no tenerlas."""
    if tx.lease_lost or lo_tx.lease_lost:
        return False
    try:
        await tx.assert_owned(verify_db=True)
        await lo_tx.assert_owned(verify_db=True)
    except Exception:  # noqa: BLE001 — perdida o incomprobable: en los dos casos no se muta más
        logger.warning("Grass Cache: no se pudo probar la exclusividad antes de un cambio", exc_info=True)
        return False
    return True


@dataclass(frozen=True, slots=True)
class CertificadoGrass:
    """La constancia de que una corrida certificó, para un perfil, exactamente este manifiesto."""

    run_id: str
    perfil: str
    manifiesto: ManifiestoGrass


# ---------------------------------------------------------------------------
# Nombres, rutas y perfil de publicación
# ---------------------------------------------------------------------------


def validar_nombre_de_perfil(perfil: str) -> str:
    """Devuelve ``perfil`` si sirve como parte del nombre de una carpeta de Windows; si no, ``ValueError``."""
    if not isinstance(perfil, str) or not perfil:
        raise ValueError(f"nombre de perfil inválido: {perfil!r}")
    if any(caracter in _PROHIBIDOS or ord(caracter) < 32 or ord(caracter) == 127 for caracter in perfil):
        raise ValueError(f"el nombre de perfil {perfil!r} tiene caracteres que Windows no admite")
    if perfil[-1] in {".", " "}:
        raise ValueError(f"el nombre de perfil {perfil!r} termina en punto o espacio")
    if perfil.split(".", 1)[0].rstrip(" ").upper() in _RESERVADOS:
        raise ValueError(f"el nombre de perfil {perfil!r} es un nombre reservado de Windows")
    if len(_PREFIJO_DEL_MOD) + len(perfil) + len(_SUFIJO_DEL_MOD) > _MAX_COMPONENTE:
        raise ValueError(f"el nombre de perfil es demasiado largo para el nombre del mod ({len(perfil)} caracteres)")
    return perfil


def nombre_del_mod(perfil: str) -> str:
    return f"{_PREFIJO_DEL_MOD}{validar_nombre_de_perfil(perfil)}{_SUFIJO_DEL_MOD}"


def hash_de_perfil(perfil: str) -> str:
    """16 hex del SHA-256 de ``casefold()``: la misma carpeta de NTFS da siempre el mismo prefijo."""
    return hashlib.sha256(perfil.casefold().encode("utf-8")).hexdigest()[:16]


def raiz_de_grass(mods_dir: pathlib.Path) -> pathlib.Path:
    """``<padre de mods>/.skyclaw/grass``: staging, backups y certificados, fuera de ``mods/``."""
    return pathlib.Path(mods_dir).parent / _NOMBRE_DE_LA_RAIZ / _NOMBRE_DE_GRASS


def _raiz_de_backups(mods_dir: pathlib.Path) -> pathlib.Path:
    return raiz_de_grass(mods_dir) / "backups"


def ruta_del_certificado(mods_dir: pathlib.Path, perfil: str) -> pathlib.Path:
    return raiz_de_grass(mods_dir) / "certificados" / f"{hash_de_perfil(perfil)}.json"


def perfil_de_publicacion(perfil: str) -> generico.PerfilDePublicacion:
    return generico.PerfilDePublicacion(
        nombre_del_mod=nombre_del_mod(perfil),
        raiz_de_backups=_raiz_de_backups,
        prefijo_de_journal=f"{_PREFIJO_DE_JOURNAL}{hash_de_perfil(perfil)}-",
        etiqueta="Grass Cache",
        recurso=RECURSO,
        logger=logger,
    )


def almacen_de_grass() -> AlmacenDeJournal:
    """Almacén propio: la cuarentena de BodySlide no frena a grass ni al revés."""
    return AlmacenDeJournal(SystemPaths.runtime_state_dir() / _NOMBRE_DEL_ALMACEN)


def journals_de_grass(almacen: AlmacenDeJournal) -> list[pathlib.Path]:
    """Toda entrada ``grass-*`` del almacén, reconocible o no: lo que no se reconoce queda en HOLD."""
    try:
        entradas = list(almacen.directorio.iterdir())
    except FileNotFoundError:
        return []
    return sorted(e for e in entradas if e.name.startswith(_PREFIJO_DE_JOURNAL))


def rutas_a_crear(
    *, mods_dir: pathlib.Path, perfil: str, run_id: str, relativas: Sequence[str]
) -> tuple[pathlib.Path, ...]:
    """Toda ruta que la publicación o su recuperación crean o mueven: staging, backup, rescate y mod final."""
    mods = pathlib.Path(os.path.abspath(mods_dir))
    mod = nombre_del_mod(perfil)
    raiz = raiz_de_grass(mods)
    bases = (mods / mod, *(raiz / n / run_id / mod for n in ("staging", "backups", generico.NOMBRE_DE_RESCATES)))
    rutas: list[pathlib.Path] = []
    for base in bases:
        rutas.append(base / NOMBRE_MANIFIESTO_GRASS)
        rutas.extend(base / _NOMBRE_DE_GRASS / relativa for relativa in relativas)
    return tuple(rutas)


def resolver_perfil(profiles_dir: pathlib.Path, perfil: str) -> str:
    """El nombre REAL de la carpeta del perfil (sin distinguir mayúsculas). Ausente o ambiguo: ``ValueError``."""
    validar_nombre_de_perfil(perfil)
    _exigir_carpeta_real(profiles_dir, "la carpeta de perfiles")
    candidatos = [
        entrada.name
        for entrada in os.scandir(profiles_dir)
        if entrada.name.casefold() == perfil.casefold() and entrada.is_dir(follow_symlinks=False)
    ]
    if not candidatos:
        raise ValueError(f"no existe el perfil '{perfil}' en '{profiles_dir}'")
    if len(candidatos) > 1:
        raise ValueError(f"el perfil '{perfil}' es ambiguo: {sorted(candidatos)}")
    return validar_nombre_de_perfil(candidatos[0])


# ---------------------------------------------------------------------------
# Helpers de disco (todos sincrónicos: corren en hilos)
# ---------------------------------------------------------------------------


def _exigir_carpeta_real(ruta: pathlib.Path, nombre: str) -> None:
    tipo = _tipo_de_enlace(ruta)
    if tipo == AUSENTE:
        raise FileNotFoundError(f"{nombre} no existe: '{ruta}'")
    if tipo is not None:
        raise OSError(f"{nombre} es un enlace: '{ruta}'")
    if not stat.S_ISDIR(os.lstat(ruta).st_mode):
        raise OSError(f"{nombre} no es una carpeta: '{ruta}'")


def _asegurar_carpeta(ruta: pathlib.Path, endurecer: Callable[[pathlib.Path], None]) -> None:
    try:
        ruta.mkdir()
    except FileExistsError:
        pass
    else:
        endurecer(ruta)
    _exigir_carpeta_real(ruta, "una carpeta de estado de Grass Cache")


def _asegurar_raiz(mods_dir: pathlib.Path, *partes: str, endurecer: Callable[[pathlib.Path], None]) -> pathlib.Path:
    """Crea (o verifica sin enlaces) ``.skyclaw/grass/<partes>`` debajo del padre de ``mods_dir``."""
    actual = pathlib.Path(mods_dir).parent
    for parte in (_NOMBRE_DE_LA_RAIZ, _NOMBRE_DE_GRASS, *partes):
        actual = actual / parte
        _asegurar_carpeta(actual, endurecer)
    return actual


def _leer_archivo_regular(ruta: pathlib.Path, *, maximo: int) -> bytes:
    """Bytes de un archivo regular que no es un enlace, acotado. ``FileNotFoundError`` si no existe."""
    tipo = _tipo_de_enlace(ruta)
    if tipo == AUSENTE:
        raise FileNotFoundError(ruta)
    if tipo is not None:
        raise OSError(f"'{ruta}' es un enlace")
    fd = os.open(ruta, os.O_RDONLY | _O_BINARY | _O_NOFOLLOW)
    try:
        estado = os.fstat(fd)
        if not stat.S_ISREG(estado.st_mode):
            raise OSError(f"'{ruta}' no es un archivo regular")
        if estado.st_size > maximo:
            raise OSError(f"'{ruta}' excede el tamaño máximo")
        with os.fdopen(fd, "rb", closefd=False) as archivo:
            return archivo.read(maximo + 1)
    finally:
        os.close(fd)


def _plugins_habilitados(plugins_txt: pathlib.Path) -> tuple[str, ...]:
    """Plugins activos de ``plugins.txt`` en orden, como texto para la huella.

    MO2 escribe ``plugins.txt`` con encoding ``System`` (cp1252 en un Windows en español), así que un
    plugin acentuado no es UTF-8 válido (review Codex #1209). Se decodifica con ``latin-1``, igual que
    ``mo2.vfs_attestation``: biyección sobre bytes, nunca falla ni pierde información y es determinista.
    """
    try:
        datos = _leer_archivo_regular(plugins_txt, maximo=_MAX_BYTES_DEL_CERTIFICADO)
        return tuple(nombre.decode("latin-1") for nombre, activo in parse_load_order_bytes(datos) if activo)
    except OSError as exc:
        raise CertificadoGrassError(f"plugins.txt ilegible para la huella ({plugins_txt}): {exc}") from exc


# ---------------------------------------------------------------------------
# Certificado (D-K1): lo escribe ``generate``, lo exige ``publicar``
# ---------------------------------------------------------------------------


def capturar_manifiesto(
    *,
    overwrite_grass_dir: pathlib.Path,
    plugins_txt: pathlib.Path,
    modlist_clon: pathlib.Path,
    mods_dir: pathlib.Path,
    overwrite_dir: pathlib.Path,
    alcance_w: Sequence[str],
) -> ManifiestoGrass:
    """Manifiesto v1 del caché que la corrida acaba de certificar. Corre bajo el lock, antes del teardown.

    ``GrassControl.ini`` es el efectivo del CLON (el del mod de config con el que NGIO generó), por eso
    la captura tiene que pasar antes de que el teardown lo retire.
    """
    try:
        artefactos = inventariar_cgid(overwrite_grass_dir)
    except ManifiestoGrassError as exc:
        raise CertificadoGrassError(f"no se pudo inventariar el caché: {exc}") from exc
    if not artefactos:
        raise CertificadoGrassError(f"el caché certificado no tiene artefactos: '{overwrite_grass_dir}'")
    plugins = _plugins_habilitados(plugins_txt)
    try:
        grasscontrol = leer_grasscontrol_efectivo(modlist_clon, mods_dir, overwrite_dir=overwrite_dir)
    except (OSError, GrassIniError, VfsAttestationError) as exc:
        raise CertificadoGrassError(f"no se pudo leer el GrassControl.ini efectivo del clon: {exc}") from exc
    if grasscontrol is None:
        raise CertificadoGrassError("el clon no tiene un GrassControl.ini efectivo: no hay huella")
    try:
        huella = calcular_huella_grass(
            plugins_y_orden=plugins,
            ini_grass_efectivo={},
            dll_hashes={},
            grasscontrol_efectivo=grasscontrol,
            alcance_w=tuple(alcance_w),
        )
        return construir_manifiesto_grass(huella=huella, artefactos=artefactos)
    except ManifiestoGrassError as exc:
        raise CertificadoGrassError(f"no se pudo armar el manifiesto: {exc}") from exc


def _canonico(datos: dict[str, Any]) -> bytes:
    return json.dumps(datos, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def escribir_certificado(
    *,
    mods_dir: pathlib.Path,
    perfil: str,
    run_id: str,
    manifiesto: ManifiestoGrass,
    endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
) -> pathlib.Path:
    """Escribe de forma atómica (temporal + ``fsync`` + ``os.replace``) el certificado del perfil."""
    if _HEX32.fullmatch(run_id) is None:
        raise CertificadoGrassError(f"run_id inválido para el certificado: {run_id!r}")
    try:
        validar_nombre_de_perfil(perfil)
        carpeta = _asegurar_raiz(mods_dir, "certificados", endurecer=endurecer)
        destino = carpeta / ruta_del_certificado(mods_dir, perfil).name
        if _tipo_de_enlace(destino) not in {None, AUSENTE}:
            raise OSError(f"el certificado '{destino}' es un enlace")
        datos: dict[str, Any] = {
            "schema_version": _SCHEMA_DEL_CERTIFICADO,
            "run_id": run_id,
            "perfil": perfil,
            "manifiesto": json.loads(serializar_manifiesto_grass(manifiesto)),
        }
        blob = json.dumps(
            {**datos, "integridad": hashlib.sha256(_canonico(datos)).hexdigest()},
            sort_keys=True,
            indent=2,
            ensure_ascii=True,
        )
        _reemplazar_atomico(destino, (blob + "\n").encode("ascii"))
    except (OSError, ValueError) as exc:
        raise CertificadoGrassError(f"no se pudo escribir el certificado de publicación: {exc}") from exc
    return destino


def leer_certificado(*, mods_dir: pathlib.Path, perfil: str) -> CertificadoGrass:
    """Lee y valida (schema v1 cerrado + integridad + perfil) el certificado. Falla cerrado."""
    ruta = ruta_del_certificado(mods_dir, perfil)
    try:
        crudo = _leer_archivo_regular(ruta, maximo=_MAX_BYTES_DEL_CERTIFICADO)
    except FileNotFoundError as exc:
        raise CertificadoGrassError(f"no hay certificado de publicación para el perfil '{perfil}'") from exc
    except OSError as exc:
        raise CertificadoGrassError(f"el certificado '{ruta}' no es legible: {exc}") from exc
    try:
        datos = json.loads(crudo.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CertificadoGrassError(f"el certificado '{ruta}' no es JSON legible: {exc}") from exc
    if not isinstance(datos, dict) or set(datos) != _CLAVES_DEL_CERTIFICADO:
        raise CertificadoGrassError(f"el certificado '{ruta}' tiene claves fuera del schema v1")
    sin_integridad = {k: v for k, v in datos.items() if k != "integridad"}
    if datos["integridad"] != hashlib.sha256(_canonico(sin_integridad)).hexdigest():
        raise CertificadoGrassError(f"el checksum del certificado '{ruta}' no coincide")
    if datos["schema_version"] != _SCHEMA_DEL_CERTIFICADO or isinstance(datos["schema_version"], bool):
        raise CertificadoGrassError(f"schema del certificado no soportado: {datos['schema_version']!r}")
    if not isinstance(datos["run_id"], str) or _HEX32.fullmatch(datos["run_id"]) is None:
        raise CertificadoGrassError("run_id del certificado inválido")
    if not isinstance(datos["perfil"], str) or datos["perfil"].casefold() != perfil.casefold():
        raise CertificadoGrassError(f"el certificado '{ruta}' es de otro perfil")
    try:
        manifiesto = deserializar_manifiesto_grass(json.dumps(datos["manifiesto"]))
    except ManifiestoGrassError as exc:
        raise CertificadoGrassError(f"el manifiesto del certificado no es válido: {exc}") from exc
    return CertificadoGrass(run_id=datos["run_id"], perfil=datos["perfil"], manifiesto=manifiesto)


# ---------------------------------------------------------------------------
# Procesos (D2, obligatoria tras F0-E6)
# ---------------------------------------------------------------------------


def listar_procesos() -> tuple[str, ...]:
    nombres: list[str] = []
    for proceso in psutil.process_iter(["name"]):
        try:
            nombre = proceso.info.get("name")
        except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied):
            continue
        if isinstance(nombre, str) and nombre:
            nombres.append(nombre)
    return tuple(nombres)


def _exigir_procesos_cerrados(process_lister: Callable[[], Iterable[str]]) -> None:
    try:
        activos = sorted({n for n in process_lister() if isinstance(n, str) and n.lower() in PROCESOS_QUE_BLOQUEAN})
    except Exception as exc:  # noqa: BLE001 — fail-closed ante cualquier fallo del observador
        raise RechazoDePublicacionError(
            _E.PROCESOS_ABIERTOS, f"No se pudo verificar que MO2 y el juego estén cerrados: {exc}"
        ) from exc
    if activos:
        raise RechazoDePublicacionError(
            _E.PROCESOS_ABIERTOS,
            f"Cerrá {', '.join(activos)} antes de publicar el caché de pasto: MO2 abierto pisa los mods nuevos.",
        )


# ---------------------------------------------------------------------------
# Staging, copia y verificación
# ---------------------------------------------------------------------------


def _mapa_de_cgid(raiz: pathlib.Path) -> dict[str, str]:
    """``ruta relativa en minúsculas → ruta relativa real`` de cada ``.cgid``, sin entrar a enlaces."""
    _exigir_carpeta_real(raiz, "el directorio del caché")
    mapa: dict[str, str] = {}

    def _recorrer(actual: pathlib.Path, prefijo: str) -> None:
        # ``with``: un enlace aborta el recorrido y el iterador no puede quedar abierto (en Windows retiene la carpeta).
        with os.scandir(actual) as entradas:
            for entrada in entradas:
                relativa = f"{prefijo}{entrada.name}"
                ruta = pathlib.Path(entrada.path)
                if link_kind_or_raise(ruta) is not None:
                    raise OSError(f"'{ruta}' es un enlace")
                modo = os.lstat(ruta).st_mode
                if stat.S_ISDIR(modo):
                    _recorrer(ruta, f"{relativa}/")
                elif stat.S_ISREG(modo) and entrada.name.lower().endswith(_SUFIJO_CGID):
                    mapa[relativa.lower()] = relativa

    _recorrer(raiz, "")
    return mapa


def _copiar_artefacto(origen: pathlib.Path, destino: pathlib.Path, *, sha256: str, tamano: int) -> None:
    """Copia ``origen`` a ``destino`` (nuevo) calculando el SHA-256 de lo que se COPIA: tiene que coincidir."""
    if link_kind_or_raise(origen) is not None:
        raise RechazoDePublicacionError(_E.CACHE_NO_COINCIDE, f"'{origen}' es un enlace")
    digest = hashlib.sha256()
    copiados = 0
    entrada = os.open(origen, os.O_RDONLY | _O_BINARY | _O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(entrada).st_mode):
            raise RechazoDePublicacionError(_E.CACHE_NO_COINCIDE, f"'{origen}' no es un archivo regular")
        salida = os.open(destino, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_BINARY, 0o644)
        try:
            while bloque := os.read(entrada, _BLOQUE):
                digest.update(bloque)
                copiados += len(bloque)
                vista = memoryview(bloque)
                while vista:
                    vista = vista[os.write(salida, vista) :]
            os.fsync(salida)
        finally:
            os.close(salida)
    finally:
        os.close(entrada)
    if digest.hexdigest() != sha256 or copiados != tamano:
        raise RechazoDePublicacionError(
            _E.CACHE_NO_COINCIDE,
            f"'{origen.name}' cambió después de verificarlo: la copia no coincide con el certificado",
        )


def _armar_staging(
    *,
    mods_dir: pathlib.Path,
    run_id: str,
    mod: str,
    overwrite_grass_dir: pathlib.Path,
    reales: dict[str, str],
    manifiesto: ManifiestoGrass,
    endurecer: Callable[[pathlib.Path], None],
    inis: Mapping[str, bytes] | None = None,
    data_root: pathlib.Path | None = None,
) -> pathlib.Path:
    """Arma ``.skyclaw/grass/staging/<run_id>/<mod>`` con la copia verificada, el manifiesto y, si se pasan,
    los INIs de consumo (PR-L, D-L3) bajo ``SKSE/Plugins``, validados con el gate de sombra compartido."""
    staging = _asegurar_raiz(mods_dir, "staging", endurecer=endurecer)
    corrida = staging / run_id
    corrida.mkdir()  # nueva por corrida: si existe, otra corrida la está usando
    if os.lstat(corrida).st_dev != os.lstat(mods_dir).st_dev:
        raise RechazoDePublicacionError(
            _E.PRECONDICION_FALLIDA, "el staging quedaría en otro volumen que mods/: el rename no sería atómico"
        )
    mod_dir = corrida / mod
    grass = mod_dir / _NOMBRE_DE_GRASS
    grass.mkdir(parents=True)
    for artefacto in manifiesto.artefactos:
        real = reales[artefacto.ruta_relativa]
        destino = grass.joinpath(*real.split("/"))
        destino.parent.mkdir(parents=True, exist_ok=True)
        _copiar_artefacto(
            overwrite_grass_dir.joinpath(*real.split("/")), destino, sha256=artefacto.sha256, tamano=artefacto.bytes
        )
    _escribir_y_sincronizar(mod_dir / NOMBRE_MANIFIESTO_GRASS, serializar_manifiesto_grass(manifiesto).encode("utf-8"))
    if inis:
        if data_root is None:
            raise ValueError("los INIs del mod exigen data_root para el gate de sombra")
        rels = tuple(_rel_del_ini(n) for n in sorted(inis))  # sólo los dos INIs de consumo, antes de escribir
        plugins = mod_dir.joinpath(*_PLUGINS_DEL_MOD)
        plugins.mkdir(parents=True)
        for nombre, datos in sorted(inis.items()):
            _escribir_y_sincronizar(plugins / nombre, datos)
        # Gate compartido (I-3): ``overwrite`` ausente o byte-idéntico, nunca una versión distinta que tape al mod.
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, rels)
    _verificar_contenido_del_mod(mod_dir, manifiesto, inis)
    return mod_dir


def _rel_del_ini(nombre: str) -> pathlib.PurePosixPath:
    if nombre not in INIS_DEL_MOD:
        raise ValueError(f"INI no admitido en el mod de caché: {nombre!r}")
    return pathlib.PurePosixPath(*_PLUGINS_DEL_MOD, nombre)


def _verificar_mod_publicado(
    mod_dir: pathlib.Path, manifiesto: ManifiestoGrass, inis: Mapping[str, bytes] | None = None
) -> None:
    """Verificación del mod YA instalado en ``mods/`` (después del rename): si falla, se revierte."""
    _verificar_contenido_del_mod(mod_dir, manifiesto, inis)


def leer_manifiesto_del_mod(mod_dir: pathlib.Path) -> ManifiestoGrass:
    """El manifiesto que trae un mod de caché publicado. ``OSError`` si falta o no es válido (fail-closed)."""
    try:
        return deserializar_manifiesto_grass(
            _leer_archivo_regular(mod_dir / NOMBRE_MANIFIESTO_GRASS, maximo=_MAX_BYTES_DEL_CERTIFICADO).decode("utf-8")
        )
    except (ManifiestoGrassError, UnicodeDecodeError) as exc:
        raise OSError(f"el manifiesto del mod '{mod_dir.name}' no es válido: {exc}") from exc


def _verificar_inis_del_mod(mod_dir: pathlib.Path, inis: Mapping[str, bytes]) -> None:
    """``SKSE/Plugins`` contiene exactamente los INIs esperados, byte a byte. Si no, ``OSError``."""
    skse = mod_dir / _PLUGINS_DEL_MOD[0]
    if sorted(e.name for e in os.scandir(skse)) != [_PLUGINS_DEL_MOD[1]]:
        raise OSError(f"el mod '{mod_dir.name}' tiene contenido inesperado en SKSE/")
    plugins = skse / _PLUGINS_DEL_MOD[1]
    if sorted(e.name for e in os.scandir(plugins)) != sorted(inis):
        raise OSError(f"el mod '{mod_dir.name}' tiene contenido inesperado en SKSE/Plugins/")
    for nombre, esperado in inis.items():
        if _leer_archivo_regular(plugins / nombre, maximo=_MAX_BYTES_DE_INI) != esperado:
            raise OSError(f"el INI '{nombre}' del mod '{mod_dir.name}' no es el que se generó")


def _verificar_contenido_del_mod(
    mod_dir: pathlib.Path, manifiesto: ManifiestoGrass, inis: Mapping[str, bytes] | None = None
) -> None:
    """El mod contiene exactamente ``grass/`` (idéntico al manifiesto), el manifiesto y, si se pasan, los INIs
    de consumo en ``SKSE/Plugins`` (byte-idénticos). Si no, ``OSError``."""
    contenido = sorted(entrada.name for entrada in os.scandir(mod_dir))
    esperado = [_NOMBRE_DE_GRASS, NOMBRE_MANIFIESTO_GRASS, *([_PLUGINS_DEL_MOD[0]] if inis else [])]
    if contenido != sorted(esperado):
        raise OSError(f"el mod '{mod_dir.name}' tiene contenido inesperado: {contenido}")
    if inis:
        _verificar_inis_del_mod(mod_dir, inis)
    verificacion = verificar_directorio_contra_manifiesto(mod_dir / _NOMBRE_DE_GRASS, manifiesto)
    if not verificacion.integro:
        raise OSError(f"el mod '{mod_dir.name}' no coincide con el manifiesto: {_describir(verificacion)}")
    try:
        escrito = deserializar_manifiesto_grass(
            _leer_archivo_regular(mod_dir / NOMBRE_MANIFIESTO_GRASS, maximo=_MAX_BYTES_DEL_CERTIFICADO).decode("utf-8")
        )
    except (ManifiestoGrassError, UnicodeDecodeError) as exc:
        raise OSError(f"el manifiesto del mod '{mod_dir.name}' no es válido: {exc}") from exc
    if escrito != manifiesto:
        raise OSError(f"el manifiesto del mod '{mod_dir.name}' no es el certificado")


def _describir(verificacion: Any) -> str:
    partes = [
        f"{nombre}: {', '.join(valores[:5])}"
        for nombre, valores in (
            ("faltantes", verificacion.faltantes),
            ("alterados", verificacion.alterados),
            ("sobrantes", verificacion.sobrantes),
            ("errores", verificacion.errores),
        )
        if valores
    ]
    return "; ".join(partes) or "sin detalle"


def _limpiar_staging(corrida: pathlib.Path) -> None:
    if _tipo_de_enlace(corrida) is None:
        rmtree_link_aware(corrida, limpiar_readonly=True)


# ---------------------------------------------------------------------------
# Publicación
# ---------------------------------------------------------------------------


def _resultado(estado: EstadoPublicacionGrass, mensaje: str = "", **extra: Any) -> dict[str, Any]:
    exito = estado is _E.PUBLICADA
    return {"success": exito, "message": "" if exito else mensaje, "estado": estado.value, **extra}


async def publicar_grass_cache(
    *,
    perfil_mo2: str,
    mods_dir: pathlib.Path,
    profiles_dir: pathlib.Path,
    overwrite_grass_dir: pathlib.Path,
    lock_manager: Any,
    snapshot_manager: Any,
    maquina: str | None,
    almacen: AlmacenDeJournal | None = None,
    process_lister: Callable[[], Iterable[str]] = listar_procesos,
    lock_factory: Callable[..., SnapshotTransactionLock] = SnapshotTransactionLock,
    endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
) -> dict[str, Any]:
    """Publica el caché certificado de ``perfil_mo2`` en su mod. Siempre devuelve el dict del contrato."""
    if not maquina:
        return _resultado(_E.PRECONDICION_FALLIDA, "Sin identidad de máquina no se journalea la publicación.")
    try:
        validar_nombre_de_perfil(perfil_mo2)
    except ValueError as exc:
        return _resultado(_E.PRECONDICION_FALLIDA, f"No se publica: {exc}")
    almacen = almacen if almacen is not None else almacen_de_grass()
    run_id = secrets.token_hex(16)
    tx = lock_factory(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        resource_id=RECURSO,
        agent_id=AGENT_ID,
        metadata={"source": "grass_publicacion"},
    )
    # Construcción literal: el censo de mutadores (``tests/test_rollback_salida.py``) la detecta así.
    autoridad = LoadOrderCoordination()
    lo_tx = autoridad.transaccion(
        agent_id=AGENT_ID, snapshot_manager=snapshot_manager, metadata={"source": "grass_publicacion"}
    )
    resultado: dict[str, Any] | None = None
    journal = EstadoDelJournal()
    try:
        async with tx, autoridad, lo_tx:
            lo_tx.acreditar_cierre()
            await tx.assert_owned(verify_db=True)
            await lo_tx.assert_owned(verify_db=True)
            try:
                resultado = await _publicar_bajo_locks(
                    tx,
                    lo_tx,
                    perfil_mo2=perfil_mo2,
                    mods_dir=pathlib.Path(os.path.abspath(mods_dir)),
                    profiles_dir=profiles_dir,
                    overwrite_grass_dir=overwrite_grass_dir,
                    maquina=maquina,
                    almacen=almacen,
                    run_id=run_id,
                    process_lister=process_lister,
                    endurecer=endurecer,
                    journal=journal,
                )
            except RechazoDePublicacionError as exc:
                resultado = _resultado(exc.estado, f"No se publicó el caché de pasto: {exc}")
            # Todo lo que mutó llegó a terminal (``mutar_hasta_terminal``): se acredita el cierre, salvo que
            # el journal haya quedado abierto en un desenlace sin confirmar (PR-L, D-L5 opción c).
            if cierre_acreditable(resultado, journal):
                lo_tx.acreditar_cierre()
    except LockAcquisitionError as exc:
        return _resultado(_E.LOCK_NO_DISPONIBLE, f"No se pudo tomar el lock de Grass Cache: {exc}")
    except LockError as exc:
        if resultado is not None and not cierre_acreditable(resultado, journal):
            # Esperado: sin acreditar, ``load-order`` conserva su reserva y lo dice al salir. El desenlace
            # real (``ROLLBACK_PENDIENTE``/``LEASE_PERDIDA``) no se enmascara.
            return {**resultado, "message": f"{resultado['message']} {MENSAJE_RESERVA_RETENIDA}".strip()}
        detalle = f"Se perdió la exclusión de Grass Cache durante la publicación: {exc}"
        if resultado is not None and resultado["success"]:
            detalle = f"El mod quedó publicado y verificado, pero la exclusión no se cerró limpia: {exc}"
        return _resultado(_E.LEASE_PERDIDA, detalle)
    assert resultado is not None  # el bloque siempre lo asigna o lanza
    return resultado


def _exigir_mod_inactivo(modlist: pathlib.Path, mod: str) -> None:
    """Publicar reemplaza el mod ENTERO: sin los INIs de consumo dejaría sin ellos a un perfil que ya lo usa (#1219)."""
    try:
        habilitado = bool(_coincidencias_de_mod(read_enabled_mods(modlist), mod)) if modlist.is_file() else False
    except VfsAttestationError as exc:
        raise RechazoDePublicacionError(_E.PRECONDICION_FALLIDA, str(exc)) from exc
    if habilitado:
        raise RechazoDePublicacionError(
            _E.PRECONDICION_FALLIDA,
            f"'{mod}' ya está habilitado en el perfil: activá el caché de nuevo, que lo publica con sus INIs",
        )


async def _publicar_bajo_locks(
    tx: Any,
    lo_tx: Any,
    *,
    perfil_mo2: str,
    mods_dir: pathlib.Path,
    profiles_dir: pathlib.Path,
    overwrite_grass_dir: pathlib.Path,
    maquina: str,
    almacen: AlmacenDeJournal,
    run_id: str,
    process_lister: Callable[[], Iterable[str]],
    endurecer: Callable[[pathlib.Path], None],
    journal: EstadoDelJournal,
    inis: Mapping[str, bytes] | None = None,
    data_root: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Publica bajo los locks que el llamador YA tomó (``grass-cache`` → ``load-order``).

    Punto de entrada interno compartido por :func:`publicar_grass_cache` y la activación de PR-L
    (``grass_activacion``), que la invoca dentro de su ÚNICA toma de locks: nunca se anidan. ``journal``
    refleja si el journal quedó en disco, para decidir si el cierre de ``load-order`` es acreditable.
    ``overwrite_grass_dir`` es la FUENTE de la copia: ``overwrite/Grass`` o, al reactivar, el ``grass/`` del
    mod ya publicado (verificado contra el certificado igual que el overwrite).
    """
    # 1. Precondiciones, TODAS bajo los locks y sin mutar (guardarraíl 1).
    try:
        perfil_real = await asyncio.to_thread(resolver_perfil, profiles_dir, perfil_mo2)
    except (OSError, ValueError) as exc:
        raise RechazoDePublicacionError(_E.PRECONDICION_FALLIDA, str(exc)) from exc
    perfil = perfil_de_publicacion(perfil_real)
    mod = perfil.nombre_del_mod
    await asyncio.to_thread(_exigir_procesos_cerrados, process_lister)
    try:
        journals = await asyncio.to_thread(journals_de_grass, almacen)
    except OSError as exc:
        # Review CodeRabbit #1209: un almacén ilegible es una precondición, no una excepción al caller.
        raise RechazoDePublicacionError(
            _E.PRECONDICION_FALLIDA, f"no se puede leer el almacén de journals: {exc}"
        ) from exc
    if inis is None:
        await asyncio.to_thread(_exigir_mod_inactivo, profiles_dir / perfil_real / "modlist.txt", mod)
    pendientes = [j for j in journals if j.name.startswith(perfil.prefijo_de_journal)]
    if pendientes:
        como_seguir = await asyncio.to_thread(como_seguir_con, perfil, pendientes[0], almacen, maquina, mods_dir)
        raise RechazoDePublicacionError(
            _E.PRECONDICION_FALLIDA,
            f"hay una publicación de '{mod}' sin recuperar ({pendientes[0].name}). {como_seguir}",
        )
    try:
        certificado = await asyncio.to_thread(
            functools.partial(leer_certificado, mods_dir=mods_dir, perfil=perfil_real)
        )
    except CertificadoGrassError as exc:
        raise RechazoDePublicacionError(_E.SIN_CERTIFICADO, str(exc)) from exc
    verificacion = await asyncio.to_thread(
        verificar_directorio_contra_manifiesto, overwrite_grass_dir, certificado.manifiesto
    )
    if not verificacion.integro:
        raise RechazoDePublicacionError(
            _E.CACHE_NO_COINCIDE,
            f"overwrite/Grass no es el caché certificado ({_describir(verificacion)}): regenerá antes de publicar.",
        )
    try:
        reales = await asyncio.to_thread(_mapa_de_cgid, overwrite_grass_dir)
    except OSError as exc:
        raise RechazoDePublicacionError(_E.CACHE_NO_COINCIDE, str(exc)) from exc
    if set(reales) != {a.ruta_relativa for a in certificado.manifiesto.artefactos}:
        raise RechazoDePublicacionError(_E.CACHE_NO_COINCIDE, "overwrite/Grass cambió mientras se verificaba")
    rutas = rutas_a_crear(mods_dir=mods_dir, perfil=perfil_real, run_id=run_id, relativas=tuple(reales.values()))
    larga = max(rutas, key=lambda ruta: len(str(ruta)))
    if len(str(larga)) >= MAX_PATH:
        raise RechazoDePublicacionError(
            _E.PRECONDICION_FALLIDA,
            f"la ruta '{larga}' ({len(str(larga))} caracteres) supera MAX_PATH ({MAX_PATH - 1}): acortá la ruta de MO2",
        )
    await tx.assert_owned(verify_db=True)
    await lo_tx.assert_owned(verify_db=True)

    # 2. Staging verificado: se arma entero ANTES de tocar ``mods/``.
    lo_tx.iniciar_mutacion()
    corrida = raiz_de_grass(mods_dir) / "staging" / run_id
    # Review Codex #1209: una cancelación ANTES del journal no tocó ``mods/``. Con la copia terminal
    # (``mutar_hasta_terminal``) y la limpieza del staging intentada, el cierre se acredita para liberar
    # la reserva de ``load-order``, igual que el camino normal (un staging que no se pudo retirar sólo se
    # loguea: vive fuera de ``mods/`` y no es estado de load-order). Desde el journal la instalación termina
    # aunque la cancelen (#1219) y acredita ella misma: si lo dejó abierto, la reserva queda para la recuperación.
    cancelada_sin_journal = False
    try:
        try:
            staging_mod = await mutar_hasta_terminal(
                functools.partial(
                    _armar_staging,
                    mods_dir=mods_dir,
                    run_id=run_id,
                    mod=mod,
                    overwrite_grass_dir=overwrite_grass_dir,
                    reales=reales,
                    manifiesto=certificado.manifiesto,
                    endurecer=endurecer,
                    inis=inis,
                    data_root=data_root,
                )
            )
        except SombraEnOverwriteError as exc:
            raise RechazoDePublicacionError(_E.INI_SOMBREADO, f"un INI de overwrite taparía al mod: {exc}") from exc
        except (OSError, GrassIniError) as exc:
            raise RechazoDePublicacionError(_E.PRECONDICION_FALLIDA, f"no se pudo armar el staging: {exc}") from exc
        if not await siguen_las_leases(tx, lo_tx):
            raise RechazoDePublicacionError(
                _E.LEASE_PERDIDA, "se perdió la exclusividad antes de publicar: mods/ no se tocó"
            )
        # Guardarraíl 1 (review CodeRabbit #1209): armar el staging puede tardar minutos; MO2 y el juego
        # se re-verifican justo antes de tocar ``mods/``. Achica la ventana, no la elimina.
        await asyncio.to_thread(_exigir_procesos_cerrados, process_lister)
        # 3. Journal + move-aside + rename + verificación + PUBLISHED.
        return await completar_hasta_terminal(
            _instalar_y_acreditar(
                tx,
                lo_tx,
                perfil=perfil,
                perfil_real=perfil_real,
                almacen=almacen,
                mods_dir=mods_dir,
                run_id=run_id,
                maquina=maquina,
                staging_mod=staging_mod,
                manifiesto=certificado.manifiesto,
                endurecer=endurecer,
                journal=journal,
                inis=inis,
            )
        )
    except asyncio.CancelledError:
        cancelada_sin_journal = not journal.abierto
        raise
    finally:
        try:
            await mutar_hasta_terminal(_limpiar_staging, corrida)
        except OSError:
            logger.warning("Grass Cache: el staging '%s' no se pudo retirar", corrida, exc_info=True)
        # Si la limpieza se cancela de nuevo, su ``CancelledError`` sale antes de llegar acá y la
        # reserva se conserva: solo se acredita lo demostrado terminal.
        if cancelada_sin_journal:
            try:
                lo_tx.acreditar_cierre()
            except LockError:
                # Nunca reemplaza a la cancelación: sin acreditar, la reserva queda para recuperar.
                logger.warning("Grass Cache: no se acreditó el cierre tras la cancelación", exc_info=True)


def como_seguir_con(
    perfil: generico.PerfilDePublicacion,
    ruta: pathlib.Path,
    almacen: AlmacenDeJournal,
    maquina: str | None,
    mods_dir: pathlib.Path,
) -> str:
    """Qué hacer con la publicación que quedó en disco. Solo lectura: el mismo diagnóstico que usa BodySlide."""
    diagnostico = generico.diagnosticar(perfil, ruta, almacen=almacen, maquina=maquina, mods_dir=mods_dir)
    return f"Para volver a publicar: {diagnostico.que_hacer}"


def que_recuperaria(
    perfil: generico.PerfilDePublicacion,
    ruta: pathlib.Path,
    almacen: AlmacenDeJournal,
    maquina: str | None,
    mods_dir: pathlib.Path,
    *,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> str:
    """Qué haría la recuperación con esta publicación; vacío si la dejaría en HOLD o no se pudo comprobar.

    Sólo lectura y sólo para OFRECER el intento. ``diagnosticar`` no mira al dueño (sus salidas empiezan por cerrar
    Sky-Claw), así que acá se exige además que haya terminado. No autoriza a escribir: :func:`generico.recuperar`
    repite todas sus pruebas bajo los locks.
    """
    diagnostico = generico.diagnosticar(perfil, ruta, almacen=almacen, maquina=maquina, mods_dir=mods_dir)
    if diagnostico.salida is not SalidaDelPendiente.REABRIR_PUBLICACION or diagnostico.sin_comprobar:
        return ""
    try:
        documento = generico.leer(perfil, almacen, ruta)
    except (JournalError, OSError):
        return ""
    termino = vivacidad(documento.duenio_pid, documento.duenio_creado) is OwnerLiveness.DEAD
    return diagnostico.detalle if termino else ""


async def _instalar_y_acreditar(tx: Any, lo_tx: Any, *, journal: EstadoDelJournal, **datos: Any) -> dict[str, Any]:
    """:func:`_instalar` y su cierre. Acredita acá porque, si la cancelaron, ya no hay quien lo haga con el resultado."""
    resultado = await _instalar(tx, lo_tx, journal=journal, **datos)
    if cierre_acreditable(resultado, journal):
        lo_tx.acreditar_cierre()
    return resultado


async def _instalar(
    tx: Any,
    lo_tx: Any,
    *,
    perfil: generico.PerfilDePublicacion,
    perfil_real: str,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    run_id: str,
    maquina: str,
    staging_mod: pathlib.Path,
    manifiesto: ManifiestoGrass,
    endurecer: Callable[[pathlib.Path], None],
    journal: EstadoDelJournal,
    inis: Mapping[str, bytes] | None = None,
) -> dict[str, Any]:
    mod = perfil.nombre_del_mod
    target = mods_dir / mod
    extra = {"perfil": perfil_real, "mod": mod, "run_id": run_id}
    try:
        pub = await asyncio.to_thread(
            functools.partial(
                generico.abrir, perfil, almacen, mods_dir=mods_dir, run_id=run_id, maquina=maquina, endurecer=endurecer
            )
        )
    except (JournalError, OSError) as exc:
        # ``abrir`` puede fallar DESPUÉS de escribir el journal (relectura distinta, ``fsync`` del directorio). El
        # estado del llamador refleja el disco, no la excepción (review CodeRabbit #1212): con el journal ahí la
        # reserva de ``load-order`` queda retenida y lo resuelve el arranque. Antes de ``abrir`` no había ninguno
        # del perfil (lo exige la precondición, bajo el lock), así que el que esté es de esta corrida; si no se
        # puede listar, se asume que quedó (fail-closed).
        try:
            journal.abierto = any(j.name.startswith(perfil.prefijo_de_journal) for j in journals_de_grass(almacen))
        except OSError:
            journal.abierto = True
        if journal.abierto:
            return _resultado(
                _E.ROLLBACK_PENDIENTE,
                f"No se journaleó la publicación ({exc}) y su journal quedó en disco: mods/ no se tocó. Para volver a "
                "publicar, cerrá Sky-Claw y volvé a abrirlo.",
                **extra,
            )
        return _resultado(_E.PRECONDICION_FALLIDA, f"No se journaleó la publicación: {exc}", **extra)
    journal.abierto = True
    if not await siguen_las_leases(tx, lo_tx):
        try:
            await asyncio.to_thread(pub.cerrar)
            journal.abierto = False
        except (JournalError, OSError):
            logger.warning("Grass Cache: el journal '%s' queda para el arranque", pub.ruta, exc_info=True)
        return _resultado(_E.LEASE_PERDIDA, "Se perdió la exclusividad antes de publicar: mods/ no se tocó.", **extra)
    # Mismo protocolo que BodySlide (review CodeRabbit #1066): una vez INTENTADO ``PUBLISHED``, restaurar
    # el mod viejo puede contradecir al journal; el veto conserva backup y journal para el arranque.
    intento_de_publicar = threading.Event()
    abortada_tras_publicar = threading.Event()
    # Deshacer también es un efecto: sin CUALQUIERA de las dos leases tampoco se restaura el mod previo.
    exclusividad_perdida = threading.Event()

    def _sin_exclusividad() -> bool:
        return bool(tx.lease_lost or lo_tx.lease_lost or exclusividad_perdida.is_set())

    async def _exigir_leases(antes_de: str) -> None:
        if not await siguen_las_leases(tx, lo_tx):
            exclusividad_perdida.set()
            raise _LeasePerdidaError(f"se perdió la exclusividad antes de {antes_de}")

    def _marcar_publicada() -> None:
        intento_de_publicar.set()
        pub.marcar_publicada()

    rollback = DirectoryRollback(
        target,
        backup_dir=pub.backup_dir,
        should_rollback=lambda: not _sin_exclusividad() and not abortada_tras_publicar.is_set(),
        limpiar_readonly_al_borrar=True,
    )
    try:
        async with rollback:
            await _exigir_leases("instalar")
            await mutar_hasta_terminal(os.rename, staging_mod, target)
            await mutar_hasta_terminal(_verificar_mod_publicado, target, manifiesto, inis)
            await _exigir_leases("confirmar")
            try:
                await mutar_hasta_terminal(_marcar_publicada)
            except BaseException:
                if intento_de_publicar.is_set():
                    abortada_tras_publicar.set()
                raise
    except Exception as exc:  # noqa: BLE001 — todo fallo del commit se clasifica abajo, nunca propaga
        detalle = str(exc)
        if rollback.rollback_completed:
            # Hermano de ``abrir`` fallido (review CodeRabbit #1212): un journal sin confirmar que no se pudo cerrar
            # sigue en disco para el arranque, así que el desenlace no puede ser ``REVERTIDA`` (que acredita el
            # cierre y libera ``load-order``); es un rollback pendiente y la reserva queda retenida (D-L5).
            try:
                await asyncio.to_thread(pub.cerrar)
                journal.abierto = False
            except (JournalError, OSError) as exc_cierre:
                logger.warning("Grass Cache: el journal '%s' queda para el arranque", pub.ruta, exc_info=True)
                return _resultado(
                    _E.ROLLBACK_PENDIENTE,
                    f"La publicación falló y el mod previo se restauró, pero su journal no se pudo cerrar "
                    f"({exc_cierre}): {detalle}. Para volver a publicar, cerrá Sky-Claw y volvé a abrirlo.",
                    **extra,
                )
            return _resultado(_E.REVERTIDA, f"La publicación falló y el mod previo se restauró: {detalle}", **extra)
        como_seguir = await asyncio.to_thread(como_seguir_con, perfil, pub.ruta, almacen, maquina, mods_dir)
        if _sin_exclusividad():
            return _resultado(
                _E.LEASE_PERDIDA,
                f"Se perdió la exclusividad durante la publicación y quedó a medias: {detalle}. {como_seguir}",
                **extra,
            )
        return _resultado(
            _E.ROLLBACK_PENDIENTE,
            f"La publicación falló y la restauración no terminó: {detalle}. {como_seguir}",
            **extra,
        )
    if rollback.finalization_completed:
        try:
            await asyncio.to_thread(pub.cerrar)
            journal.abierto = False
        except (JournalError, OSError):
            logger.warning("Grass Cache: el journal '%s' queda para el arranque", pub.ruta, exc_info=True)
    else:
        # El journal sigue en PUBLISHED: el arranque descarta el backup redundante.
        logger.warning("Grass Cache: el backup de '%s' no se descartó; lo descarta el arranque", target)
    logger.info("Grass Cache: '%s' publicado con %d artefactos.", mod, len(manifiesto.artefactos))
    return _resultado(_E.PUBLICADA, artefactos=len(manifiesto.artefactos), **extra)


# ---------------------------------------------------------------------------
# Recuperación (consumidor: el arranque, bajo el lock ``grass-cache``)
# ---------------------------------------------------------------------------


def _perfiles_por_hash(profiles_dir: pathlib.Path) -> dict[str, list[str]]:
    _exigir_carpeta_real(profiles_dir, "la carpeta de perfiles")
    por_hash: dict[str, list[str]] = {}
    for entrada in os.scandir(profiles_dir):
        if not entrada.is_dir(follow_symlinks=False):
            continue
        try:
            validar_nombre_de_perfil(entrada.name)
        except ValueError:
            continue
        por_hash.setdefault(hash_de_perfil(entrada.name), []).append(entrada.name)
    return por_hash


def _hold(ruta: pathlib.Path, detalle: str) -> InformeDeRecuperacion:
    logger.warning("Grass Cache: journal '%s' en %s: %s", ruta.name, Veredicto.HOLD_IDENTIDAD.value, detalle)
    return InformeDeRecuperacion(Veredicto.HOLD_IDENTIDAD, ruta, detalle)


def recuperar_publicaciones_grass(
    *,
    almacen: AlmacenDeJournal,
    mods_dir: pathlib.Path,
    profiles_dir: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> tuple[InformeDeRecuperacion, ...]:
    """Recupera cada publicación de grass del almacén. Debe correr bajo el lock ``grass-cache``.

    Un journal cuyo perfil no se puede identificar sin ambigüedad (nombre irreconocible, perfil borrado,
    dos carpetas que sólo difieren en mayúsculas o ``profiles/`` ilegible) queda en HOLD sin tocarlo.
    """
    journals = journals_de_grass(almacen)
    if not journals:
        return ()
    perfiles: dict[str, list[str]] | None
    try:
        perfiles = _perfiles_por_hash(profiles_dir)
    except OSError as exc:
        logger.warning("Grass Cache: no se pudo leer '%s' para recuperar publicaciones: %s", profiles_dir, exc)
        perfiles = None
    informes: list[InformeDeRecuperacion] = []
    for ruta in journals:
        coincidencia = _PATRON_DE_JOURNAL.fullmatch(ruta.name)
        if coincidencia is None:
            informes.append(_hold(ruta, "nombre de journal de grass no reconocido"))
            continue
        if perfiles is None:
            informes.append(_hold(ruta, "la carpeta de perfiles no es legible"))
            continue
        nombres = perfiles.get(coincidencia.group(1), [])
        if len(nombres) != 1:
            motivo = "ningún perfil corresponde al journal" if not nombres else f"perfil ambiguo: {sorted(nombres)}"
            informes.append(_hold(ruta, motivo))
            continue
        informes.append(
            generico.recuperar(
                perfil_de_publicacion(nombres[0]),
                ruta,
                almacen=almacen,
                mods_dir=mods_dir,
                maquina=maquina,
                vivacidad=vivacidad,
            )
        )
    return tuple(informes)
