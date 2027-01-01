"""Resolución de fuentes de plugins y load order para el preflight (T-30w).

Traduce el entorno en el **snapshot** que necesitan los sensores de masters
(T-30·1), de orden (T-31) y de límites full/light (T-30·2):

* ``plugin_dirs`` — dónde viven los archivos de plugin: cada carpeta de mod de
  MO2 (``<mo2>/mods/<mod>/``, los plugins van en su raíz) más la ``Data`` del
  juego (masters base: Skyrim.esm/Update.esm…). Los sensores no recorren
  recursivo, por eso se enumeran las carpetas de mods una a una.
* ``explicit_enabled_plugins`` — lo que MO2 activa explícitamente en
  ``plugins.txt``: solo las líneas activas (marca ``*``), con el fallback
  histórico "listar == activar" cuando ninguna línea lleva ``*``.
* ``implicit_official_masters`` — los masters base y el contenido de
  ``Skyrim.ccc`` presentes en la ``Data`` del juego. El motor los carga
  siempre y MO2 no los marca en ``plugins.txt``. La disponibilidad
  física manda (y solo ``Data`` es la autoridad): un oficial ausente del disco
  no se transforma en presente, y una copia dentro de un mod deshabilitado no
  lo vuelve implícito.
* ``ordered_plugins`` — el orden conocido del perfil (``loadorder.txt``, o el
  orden de líneas de ``plugins.txt`` si aquel no existe). Estar listado ahí no
  implica estar habilitado.
* ``activation_source_status`` — si la fuente de activación existía y se pudo
  leer (``absent``/``ok``/``unreadable``). Una fuente esperada pero ilegible
  deja el estado de activación DESCONOCIDO: los oficiales instalados no pueden
  volver el snapshot "configurado" (fail-closed).
* ``effective_enabled_plugins`` — la unión semántica de
  ``explicit_enabled_plugins`` + ``implicit_official_masters``, deduplicada
  case-insensitive y ordenada de forma determinista. Es el universo sobre el
  que razonan los tres sensores del preflight.

Modelar los conceptos por separado es el fix de #585: el modelo viejo
colapsaba "habilitado explícitamente por MO2" con "carga en el load order
efectivo", así que un master oficial instalado y ausente de ``plugins.txt``
terminaba reportado como ``disabled``.

Función pura y best-effort (un entorno a medio configurar produce fuentes
vacías, nunca una excepción) para que el cableado en
``LootSortingService._ensure_preflight`` sea trivial y esto sea testeable con
un fixture MO2 en tmp.
"""

from __future__ import annotations

import logging
import os
import pathlib
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from sky_claw.local.mo2.plugins_txt import texto_de_plugins_tolerante

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from sky_claw.app.core.path_resolver import PathResolutionService

logger = logging.getLogger(__name__)

__all__ = [
    "OFFICIAL_MASTERS",
    "ActivationSourceStatus",
    "PluginSources",
    "fuentes_de_plugins_del_entorno",
    "modlist_junto_a",
    "contenido_cc_declarado",
    "implicit_official_masters",
    "lineas_contenido_cc",
    "resolve_plugin_sources",
]

#: Estado de la fuente de activación del perfil (``plugins.txt``; en el
#: fallback histórico, ``loadorder.txt``):
#:
#: * ``absent`` — no existía ningún archivo de activación.
#: * ``ok`` — existía y se leyó completo.
#: * ``unreadable`` — existía pero la lectura falló: el estado de activación es
#:   DESCONOCIDO y los sensores no deben afirmar nada sobre ese universo.
ActivationSourceStatus = Literal["absent", "ok", "unreadable"]

#: Masters oficiales de Skyrim SE/AE que el motor carga implícitamente cuando
#: el archivo está presente en la ``Data`` del juego. NO incluye Creation Club
#: (``cc*``): su activación depende de fuentes explícitas y un prefijo no
#: alcanza como evidencia (política congelada por test).
OFFICIAL_MASTERS: tuple[str, ...] = (
    "Skyrim.esm",
    "Update.esm",
    "Dawnguard.esm",
    "HearthFires.esm",
    "Dragonborn.esm",
)


@dataclass(frozen=True, slots=True)
class PluginSources:
    """Snapshot del load order del perfil para los sensores del preflight.

    Attributes:
        plugin_dirs: Directorios donde viven los plugins, en orden de
            precedencia del VFS (overwrite → mods → Data).
        explicit_enabled_plugins: Activación explícita de MO2 (``plugins.txt``;
            ``loadorder.txt`` como fallback histórico "listar == activar").
        implicit_official_masters: Masters oficiales presentes en la ``Data``
            del juego que el motor carga sin que ``plugins.txt`` los marque.
        ordered_plugins: Orden conocido del perfil (``loadorder.txt``); vacío
            sin archivos de load order. Orden no es habilitación.
        activation_source_status: ``"ok"`` si la fuente de activación se leyó,
            ``"absent"`` si no existía, ``"unreadable"`` si existía pero la
            lectura falló. Con ``"unreadable"`` el estado de activación es
            desconocido y los sensores no se cablean (fail-closed). El default
            ``"ok"`` es para snapshots construidos a mano con datos conocidos.
        capas_del_perfil: Las carpetas que el juego ve de verdad: ``overwrite``, los
            mods HABILITADOS del ``modlist.txt`` (mayor prioridad primero) y
            ``Data``. Es lo que decide qué copia de un plugin carga cuando hay
            más de una; ``plugin_dirs`` también trae las deshabilitadas. ``None``
            si no hay un ``modlist.txt`` legible, o si una capa no se pudo listar o la
            rechazó el sandbox: no se sabe qué copia gana.
    """

    plugin_dirs: tuple[pathlib.Path, ...]
    explicit_enabled_plugins: tuple[str, ...]
    implicit_official_masters: tuple[str, ...] = ()
    ordered_plugins: tuple[str, ...] = ()
    activation_source_status: ActivationSourceStatus = "ok"
    capas_del_perfil: tuple[pathlib.Path, ...] | None = None

    @property
    def dirs_para_flags(self) -> tuple[pathlib.Path, ...]:
        """Dónde leer el header de un plugin: las capas del perfil o, si no se conocen, ``plugin_dirs``.

        Flags, masters y versión salen del mismo header, así que todos los sensores miran acá. El fallback
        es de los sensores informativos (preflight, post-run, preview): sin saber qué copia gana, callar
        taparía los problemas de los plugins que tienen una sola. Un gate que decide solo no lo usa: una
        copia de un mod deshabilitado podría aprobarle una lista excedida (review Codex #1243).
        """
        return self.plugin_dirs if self.capas_del_perfil is None else self.capas_del_perfil

    @property
    def effective_enabled_plugins(self) -> tuple[str, ...]:
        """Explícitos + oficiales implícitos, deduplicados y ordenados.

        Orden determinista: primero los oficiales implícitos en orden canónico
        (el motor los carga siempre antes que todo, sin importar dónde los
        liste el perfil); después ``ordered_plugins`` filtrado al conjunto
        efectivo (el orden del perfil manda para el resto); al final lo
        explícito que no aparezca en ninguna de las dos fuentes, en orden de
        activación. La deduplicación es case-insensitive (semántica Windows) y
        conserva la primera grafía vista.
        """
        efectivos = {nombre.casefold() for nombre in self.explicit_enabled_plugins}
        efectivos.update(nombre.casefold() for nombre in self.implicit_official_masters)

        resultado: list[str] = []
        vistos: set[str] = set()

        # 1. Oficiales implícitos: el motor los carga primero, en orden canónico.
        for nombre in self.implicit_official_masters:
            clave = nombre.casefold()
            if clave in efectivos and clave not in vistos:
                vistos.add(clave)
                resultado.append(nombre)
        # 2. Orden del perfil, filtrado al conjunto efectivo.
        for nombre in self.ordered_plugins:
            clave = nombre.casefold()
            if clave in efectivos and clave not in vistos:
                vistos.add(clave)
                resultado.append(nombre)
        # 3. Explícitos que el orden del perfil no listaba.
        for nombre in self.explicit_enabled_plugins:
            clave = nombre.casefold()
            if clave in efectivos and clave not in vistos:
                vistos.add(clave)
                resultado.append(nombre)
        return tuple(resultado)

    def con_oficiales_implicitos(self, plugins: Iterable[str]) -> list[str]:
        """*plugins* más los oficiales implícitos que no liste, adelante y sin duplicar.

        Para quien ya leyó la activación con su propia política (el gate M-04, el preview) y solo
        necesita sumar lo que el motor carga por su cuenta: MO2 no marca los oficiales en
        ``plugins.txt``, pero ocupan slot igual.
        """
        activos = list(plugins)
        listados = {nombre.casefold() for nombre in activos}
        return [*(o for o in self.implicit_official_masters if o.casefold() not in listados), *activos]


def fuentes_de_plugins_del_entorno(
    path_resolver: PathResolutionService,
    *,
    validar: Callable[[pathlib.Path], pathlib.Path | None],
    modlist_file: pathlib.Path | None = None,
) -> PluginSources:
    """Carpetas de plugins (y oficiales presentes) de la instancia MO2 que resuelve *path_resolver*.

    La ÚNICA traducción entorno → carpetas para quien cuenta el límite de plugins sin tener a mano las
    raíces ya resueltas: el preview la tenía propia y el gate M-04 no tenía ninguna, así que uno leía los
    flags reales y el otro contaba por extensión.

    Best-effort: sin rutas resolubles devuelve fuentes vacías y el validador degrada solo, con su warning.
    No lee la activación (``plugins.txt``/``loadorder.txt``): cada consumidor tiene su política congelada.

    Args:
        path_resolver: El de la sesión. Los ``isinstance`` defienden de resolvers mockeados.
        validar: Validación contra el sandbox de cada carpeta, antes de abrir headers ahí (zero-trust,
            review Copilot #267). Una carpeta que devuelve ``None`` o lanza se descarta con log; si era
            una capa del perfil, ``capas_del_perfil`` queda en ``None``.
        modlist_file: ``modlist.txt`` del perfil consultado, para ``capas_del_perfil``.
    """
    from sky_claw.app.core.path_resolver import MODS_DIR_UNAVAILABLE

    skyrim = path_resolver.get_skyrim_path()
    # Raíz de DATOS (no instalación): mods/overwrite cuelgan de la instancia.
    mo2: pathlib.Path | None = path_resolver.get_mo2_instance_data_root()
    if not isinstance(mo2, pathlib.Path):
        # Auto-detección de MO2 (mismo fallback que el preflight de LOOT): sin MO2_PATH pero con
        # instancia detectable se siguen leyendo headers reales (review Codex #267). Solo sin
        # selección explícita: con un hint presente pero inválido, detectar otro árbol violaría el
        # fail-closed.
        detectado = None if path_resolver.has_explicit_mo2_install_selection() else path_resolver.detect_mo2_path()
        mo2 = detectado if isinstance(detectado, pathlib.Path) else None
    # El MODS_DIR declarado manda sobre <datos>/mods (``mod_directory`` custom).
    declarado = path_resolver.get_mo2_mods_path_best_effort()
    mods_dir: pathlib.Path | None = None
    if mo2 is not None and declarado is not MODS_DIR_UNAVAILABLE:
        mods_dir = declarado if isinstance(declarado, pathlib.Path) else mo2 / "mods"
    if modlist_file is not None:
        try:
            modlist_file = validar(modlist_file)
        except Exception as exc:  # boundary: sin modlist confiable no se afirma qué copia gana
            logger.debug("modlist.txt descartado (fuera del sandbox): %s — %s", modlist_file, exc)
            modlist_file = None
    fuentes = resolve_plugin_sources(
        game_data_dir=skyrim / "Data" if isinstance(skyrim, pathlib.Path) else None,
        mo2_mods_dir=mods_dir,
        mo2_overwrite_dir=mo2 / "overwrite" if mo2 is not None else None,
        modlist_file=modlist_file,
    )
    validadas: dict[pathlib.Path, pathlib.Path] = {}
    for carpeta in fuentes.plugin_dirs:
        try:
            validada = validar(carpeta)
        except Exception as exc:  # boundary: descartar la carpeta insegura, no propagar
            logger.debug("Carpeta de plugins descartada (fuera del sandbox): %s — %s", carpeta, exc)
            continue
        if validada is not None:
            validadas[carpeta] = validada
    capas = fuentes.capas_del_perfil
    return replace(
        fuentes,
        plugin_dirs=tuple(validadas.values()),
        # Las capas son un subconjunto de plugin_dirs: se validan una sola vez. Si falta una, no se sabe
        # qué copia gana: saltearla le cedería el flag a la de abajo.
        capas_del_perfil=(
            None if capas is None or any(c not in validadas for c in capas) else tuple(validadas[c] for c in capas)
        ),
    )


def resolve_plugin_sources(
    *,
    game_data_dir: pathlib.Path | None,
    mo2_mods_dir: pathlib.Path | None,
    mo2_overwrite_dir: pathlib.Path | None = None,
    plugins_file: pathlib.Path | None = None,
    order_file: pathlib.Path | None = None,
    modlist_file: pathlib.Path | None = None,
) -> PluginSources:
    """Arma el snapshot de plugins/load order desde el entorno (best-effort).

    Los dos archivos aportan información distinta y se leen por separado:
    ``plugins.txt`` da la **activación** explícita y ``loadorder.txt`` el
    **orden** del perfil. Preferir uno y descartar el otro pierde semántica
    (bug de #585).

    Args:
        game_data_dir: ``Data`` del juego (masters base). ``None`` si no se sabe.
        mo2_mods_dir: ``<mo2>/mods``; se enumeran sus subcarpetas. ``None`` si no
            hay instancia MO2.
        mo2_overwrite_dir: ``<mo2>/overwrite``, donde caen los plugins generados
            (bashed patch, DynDOLOD…). Máxima precedencia en el VFS de MO2.
        plugins_file: ``plugins.txt`` del perfil (activación con ``*``). ``None``
            si no existe; en ese caso ``order_file`` cae al fallback histórico
            "listar == activar".
        order_file: ``loadorder.txt`` del perfil (orden). ``None`` si no existe;
            el orden queda vacío y el efectivo se deriva con oficiales primero.
        modlist_file: ``modlist.txt`` del perfil. Sin pasarlo se busca al lado de
            ``plugins_file`` / ``order_file``: MO2 guarda los tres juntos. Quien
            los toma de otro lado (LOOT, de ``%LOCALAPPDATA%``) tiene que pasarlo.

    Returns:
        :class:`PluginSources` (tuplas vacías ante fuentes ausentes/ilegibles).
        Un ``plugins_file`` (o el ``order_file`` del fallback) existente pero
        ilegible se refleja en ``activation_source_status="unreadable"``; el
        snapshot no debe tratarse como configuración válida.
    """
    plugin_dirs = _resolve_plugin_dirs(game_data_dir, mo2_mods_dir, mo2_overwrite_dir)
    activation = _parse_activation(plugins_file if plugins_file is not None else order_file)
    if activation is None:
        activation_source_status: ActivationSourceStatus = "unreadable"
        explicit: tuple[str, ...] = ()
    else:
        explicit = activation
        activation_source_status = "ok" if plugins_file is not None else "absent"
    ordered = _parse_order(order_file) if order_file is not None else _parse_order(plugins_file)
    return PluginSources(
        plugin_dirs=plugin_dirs,
        explicit_enabled_plugins=explicit,
        implicit_official_masters=implicit_official_masters(game_data_dir),
        ordered_plugins=ordered,
        activation_source_status=activation_source_status,
        capas_del_perfil=_capas_del_perfil(
            modlist_file if modlist_file is not None else modlist_junto_a(plugins_file, order_file),
            game_data_dir,
            mo2_mods_dir,
            mo2_overwrite_dir,
        ),
    )


def modlist_junto_a(*archivos: pathlib.Path | None) -> pathlib.Path | None:
    """``modlist.txt`` al lado del primero de *archivos* que lo tenga, o ``None`` (p. ej. ``%LOCALAPPDATA%``)."""
    for archivo in archivos:
        if archivo is None:
            continue
        candidato = archivo.parent / "modlist.txt"
        try:
            if candidato.is_file():
                return candidato
        except OSError as exc:
            logger.debug("No se pudo inspeccionar %s: %s", candidato, exc)
    return None


def _capas_del_perfil(
    modlist_file: pathlib.Path | None,
    game_data_dir: pathlib.Path | None,
    mo2_mods_dir: pathlib.Path | None,
    mo2_overwrite_dir: pathlib.Path | None,
) -> tuple[pathlib.Path, ...] | None:
    """Overlay del perfil para resolver qué copia de un plugin gana; ``None`` si no se puede afirmar."""
    if modlist_file is None or mo2_mods_dir is None:
        return None
    # Import perezoso: vfs_attestation importa este módulo.
    from sky_claw.local.mo2.ganadores import _clave_de_mod
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods

    try:
        habilitados = read_enabled_mods(modlist_file)
        # Por enumeración y no por concatenación: el nombre del modlist nunca arma una ruta.
        carpetas = {_clave_de_mod(entry.name): entry for entry in mo2_mods_dir.iterdir()}
    except (VfsAttestationError, OSError) as exc:
        logger.warning("No se sabe qué copia de cada plugin gana en el perfil (%s): %s", modlist_file, exc)
        return None
    # read_enabled_mods da prioridad creciente; acá gana el primero.
    mods = (carpetas.get(_clave_de_mod(nombre)) for nombre in reversed(habilitados))
    capas: list[pathlib.Path] = []
    for carpeta in (mo2_overwrite_dir, *mods, game_data_dir):
        if carpeta is None:
            continue
        try:
            with os.scandir(carpeta):
                capas.append(carpeta)
        except (FileNotFoundError, NotADirectoryError):
            continue  # ausencia probada: no aporta plugins
        except OSError as exc:
            # Saltearla le cedería el flag a la copia de abajo.
            logger.warning("No se sabe qué copia de cada plugin gana en el perfil (%s): %s", carpeta, exc)
            return None
    return tuple(capas)


def _resolve_plugin_dirs(
    game_data_dir: pathlib.Path | None,
    mo2_mods_dir: pathlib.Path | None,
    mo2_overwrite_dir: pathlib.Path | None,
) -> tuple[pathlib.Path, ...]:
    # Orden = precedencia del VFS de MO2 (los checkers hacen first-match):
    # overwrite gana sobre los mods, y los mods sobre la Data base. Entre mods
    # el orden es alfabético e incluye los deshabilitados: sirve para saber si un
    # plugin EXISTE, no qué copia gana (para eso, ``capas_del_perfil``).
    dirs: list[pathlib.Path] = []
    if _is_dir(mo2_overwrite_dir):
        assert mo2_overwrite_dir is not None
        dirs.append(mo2_overwrite_dir)
    if mo2_mods_dir is not None:
        try:
            entries = sorted(mo2_mods_dir.iterdir())
        except OSError as exc:
            logger.debug("No se pudo enumerar %s: %s", mo2_mods_dir, exc)
            entries = []
        for entry in entries:
            if _is_dir(entry):
                dirs.append(entry)
    if _is_dir(game_data_dir):
        assert game_data_dir is not None
        dirs.append(game_data_dir)
    return tuple(dirs)


def contenido_cc_declarado(game_data_dir: pathlib.Path) -> tuple[bytes, ...]:
    """Líneas de Skyrim.ccc en el orden que declara la instalación de MO2.

    Mantener los bytes hasta el consumidor conserva la identidad del protocolo
    USVFS. El preflight además exige un plugin físicamente presente en Data.
    """
    try:
        data = (game_data_dir.parent / "Skyrim.ccc").read_bytes()
    except OSError:
        return ()
    return lineas_contenido_cc(data)


def lineas_contenido_cc(data: bytes) -> tuple[bytes, ...]:
    """Separar una captura de Skyrim.ccc como lo hace la sesión de MO2."""
    lineas = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
    return tuple(nombre for linea in lineas if (nombre := linea.strip(b" \t")))


def implicit_official_masters(game_data_dir: pathlib.Path | None) -> tuple[str, ...]:
    """Masters base y contenido declarado presentes en la ``Data`` del juego.

    Solo ``Data`` es la autoridad: el motor carga esos masters desde ahí, no
    desde ``mods/``. Buscar en todas las carpetas de mods (incluidas las
    deshabilitadas) convertiría un oficial ausente en un falso activo y además
    recorrería árboles que el caller todavía no validó (reviews del PR #595).
    El matching es case-insensitive (semántica Windows) y se devuelve la grafía
    canónica, en orden oficial.
    """
    if game_data_dir is None:
        return ()
    try:
        if not game_data_dir.is_dir():
            return ()
        entries = sorted(game_data_dir.iterdir())
    except OSError as exc:
        logger.debug("No se pudo inspeccionar %s: %s", game_data_dir, exc)
        return ()

    # No inferir activación a partir de un prefijo ni de un mod instalado.
    # El filtro por el nombre de entrada evita interpretar una declaración como ruta.
    declarados = tuple(n.decode("latin-1") for n in contenido_cc_declarado(game_data_dir))
    oficiales = dict.fromkeys((*OFFICIAL_MASTERS, *declarados))
    buscados = {n.lower() for n in oficiales if n.lower().endswith((".esm", ".esl", ".esp"))}
    presentes: dict[str, str] = {}
    for entry in entries:
        clave = entry.name.lower()
        if clave not in buscados:
            continue
        try:
            if entry.is_file():
                presentes[clave] = entry.name
        except OSError as exc:
            logger.debug("No se pudo inspeccionar %s: %s", entry, exc)
    resultado: list[str] = []
    for nombre in oficiales:
        instalado = presentes.pop(nombre.lower(), None)
        if instalado is not None:
            resultado.append(nombre if nombre in OFFICIAL_MASTERS else instalado)
    return tuple(resultado)


def _is_dir(path: pathlib.Path | None) -> bool:
    if path is None:
        return False
    try:
        return path.is_dir()
    except OSError as exc:
        logger.debug("No se pudo inspeccionar %s: %s", path, exc)
        return False


def _read_entries(path: pathlib.Path | None) -> tuple[str, ...] | None:
    """Líneas útiles del archivo (sin vacías ni comentarios).

    ``None`` cuando el archivo existe pero no se pudo leer (OSError): es un
    dato distinto de "vacío" y quien decide no puede colapsarlos.
    """
    if path is None:
        return ()
    try:
        # Tolerante: un byte suelto no debe tirar la decodificación y borrar el load
        # order entero (best-effort real; precedente en chain_preview_service — review #252).
        text = texto_de_plugins_tolerante(path.read_bytes())
    except OSError as exc:
        logger.debug("No se pudo leer el load order %s: %s", path, exc)
        return None

    entries = [line.strip() for line in text.splitlines()]
    return tuple(line for line in entries if line and not line.startswith("#"))


def _parse_activation(path: pathlib.Path | None) -> tuple[str, ...] | None:
    """Plugins habilitados explícitamente según ``plugins.txt``/``loadorder.txt``.

    En ``plugins.txt`` moderno solo las líneas con ``*`` están activas; si
    ninguna lo trae (formato viejo donde listar == activar), se caen a
    considerarlas todas. Para ``loadorder.txt`` (o cualquier otro nombre),
    listar == activar es el fallback histórico.

    ``None`` propaga que la fuente existe pero no pudo leerse (activación
    desconocida); ``()`` es un archivo legible sin entradas.
    """
    entries = _read_entries(path)
    if entries is None:
        return None
    if not entries:
        return ()
    if path is not None and path.name.lower() == "plugins.txt":
        starred = tuple(line[1:].strip() for line in entries if line.startswith("*"))
        if starred:
            return starred
    return tuple(line.lstrip("*").strip() for line in entries)


def _parse_order(path: pathlib.Path | None) -> tuple[str, ...]:
    """Orden del perfil: todas las líneas, sin ``*`` y en el orden del archivo.

    Un archivo ilegible degrada a orden vacío (el estado de activación ya lo
    señaliza ``activation_source_status``).
    """
    entries = _read_entries(path)
    if entries is None:
        return ()
    return tuple(line.lstrip("*").strip() for line in entries)
