"""Lo que se decide ANTES de preguntarle al operador si genera la caché de pasto (PR-M).

Generar lleva horas y ocupa Skyrim: la pregunta tiene que llegar con la lista de mundos ya calculada, y sólo si la
corrida puede arrancar (H-6). Acá está la parte pura de esa preparación; :class:`GrassCacheService` la usa desde
``preparar_generacion`` y desde el estado, que son las mismas para la ventana, Telegram y el chat.

**Por qué hay una huella.** Entre el análisis y la corrida pasa la espera del operador, que puede ser de una hora. Si
en el medio cambió un mod, un plugin o el orden, los mundos aprobados ya no son los del perfil: la generación compara
la huella bajo los locks y no arranca.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from sky_claw.local.mo2.grass_consumo import resolver_carpeta_de_mod
from sky_claw.local.mo2.grass_overlay import _resolver_sin_enlaces
from sky_claw.local.mo2.vfs_attestation import read_enabled_mods
from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from sky_claw.local.mo2.vfs_quarantine import como_liberar
from sky_claw.local.tools.grass_activacion import EstadoGrass
from sky_claw.local.tools.grass_ini import _read_regular_file_beneath, _resolver_ruta_ci_sin_enlaces

if TYPE_CHECKING:
    from sky_claw.local.tools.grass_cache_safety import GrassCacheMode, InventarioCache
    from sky_claw.local.tools.grass_ini_overwrite import IniEnOverwrite
    from sky_claw.local.xedit.grass_analyzer import AlcanceDeGeneracion, ZeroBoundReport

__all__ = [
    "EXPLICACION",
    "PlanDeGeneracion",
    "avisos_del_analisis",
    "huella_del_perfil",
    "modos_posibles",
    "motivo_si_el_broker_no_puede_servir",
    "resumir_mundos",
]

_ARCHIVOS_DEL_PERFIL: Final = (
    "modlist.txt",
    "plugins.txt",
    "loadorder.txt",
    "settings.ini",
    "skyrim.ini",
    "skyrimprefs.ini",
    "skyrimcustom.ini",
)
_AJUSTES_SKSE: Final = (
    "GrassControl.ini",
    "GrassCacheHelperNG.ini",
    "po3_SeasonsOfSkyrim.ini",
    "NGIO-NG.dll",
    "GrassControl.dll",
    "GrassCacheHelperNG.dll",
    "po3_SeasonsOfSkyrim.dll",
)
_PLUGINS: Final = (".esp", ".esm", ".esl")
_MUNDOS_A_LA_VISTA: Final = 6

#: Qué significa cada estado y qué conviene hacer, para quien no conoce el tema. Una sola fuente para la ventana y el
#: agente; ``tests/test_grass_preparacion.py`` exige que estén todos.
EXPLICACION: Final[Mapping[EstadoGrass, str]] = MappingProxyType(
    {
        EstadoGrass.BLOQUEADA_POR_JOURNAL: (
            "Una operación anterior quedó a medias. Sky-Claw intenta terminarla o deshacerla al abrirse y al volver a "
            "activar; hasta entonces no toca nada."
        ),
        EstadoGrass.BLOQUEADA_POR_RESERVA: (
            "Otra operación tiene reservado el orden de carga. Esperá a que termine; si no hay ninguna, el detalle "
            "dice cómo liberarla."
        ),
        EstadoGrass.CONSUMIDOR_SIN_CACHE: (
            "El juego está configurado para usar la caché de pasto y le falta: puede verse sin pasto. Volvé a "
            "activarla, o desactivala."
        ),
        EstadoGrass.CONFLICTO_MULTI_PERFIL: (
            "Otro perfil de MO2 usa la misma caché de overwrite: activarla acá lo dejaría sin pasto."
        ),
        EstadoGrass.SIN_CACHE: "Todavía no hay una caché de pasto generada para este perfil.",
        EstadoGrass.NO_CERTIFICADA: (
            "Hay archivos de caché, pero Sky-Claw no los generó o no los pudo comprobar. Regeneralos para poder "
            "activarlos."
        ),
        EstadoGrass.OBSOLETA: (
            "La caché se generó con otros plugins o con otros ajustes de pasto. Regenerala para que coincida."
        ),
        EstadoGrass.SOMBREADA: (
            "Otro archivo tapa a la caché o a sus ajustes. El detalle dice cuál, y si se arregla volviendo a activar."
        ),
        EstadoGrass.SIN_PUBLICAR: "La caché está generada y comprobada. Falta activarla.",
        EstadoGrass.FRESCA: "La caché de pasto está generada, comprobada y al día con este perfil.",
    }
)


@dataclass(frozen=True, slots=True)
class PlanDeGeneracion:
    """Lo que el operador aprueba. Viaja de la preparación a la corrida; nunca sale del proceso.

    Attributes:
        mundos: EditorIDs que se le van a pedir a NGIO.
        huella: :func:`huella_del_perfil` con la que se calcularon.
        avisos: Textos para el pedido de aprobación y el resultado.
    """

    mundos: tuple[str, ...]
    huella: str
    avisos: tuple[str, ...] = ()
    ini_en_overwrite: IniEnOverwrite | None = field(default=None, repr=False)


def huella_del_perfil(
    *,
    data_root: pathlib.Path,
    mods_dir: pathlib.Path,
    perfil: str,
    game_path: pathlib.Path,
    conflicting_mods: Sequence[str] = (),
) -> str:
    """SHA-256 de lo que decide qué mundos tienen pasto: mods, plugins, orden y los archivos de plugin que se cargan.

    De los plugins toma nombre, tamaño y fecha, no el contenido: es lo que cambia al actualizarlos o editarlos, y leer
    varios GB en cada consulta no se justifica.

    Raises:
        OSError, VfsAttestationError: algo no se puede leer. Sin huella no hay con qué comparar.
    """
    digest = hashlib.sha256()

    def _anotar(*campos: object) -> None:
        for campo in campos:
            dato = campo if isinstance(campo, bytes) else str(campo).encode("utf-8", "surrogatepass")
            digest.update(len(dato).to_bytes(8, "big") + dato)

    _anotar(data_root.absolute(), mods_dir.absolute(), perfil, game_path.absolute())
    carpeta = data_root / "profiles" / perfil
    for nombre in _ARCHIVOS_DEL_PERFIL:
        # SSEEdit toma también SkyrimCustom.ini desde el directorio del clon (-M:).
        relativa = _resolver_ruta_ci_sin_enlaces(carpeta, (nombre,)) or pathlib.PurePosixPath(nombre)
        datos = _read_regular_file_beneath(carpeta, relativa, allow_missing=True)
        _anotar(nombre, datos is not None, datos or b"")
    _anotar(*sorted(mod.lower() for mod in conflicting_mods))
    capas: list[pathlib.Path | None] = [game_path / "Data", data_root / "overwrite"]
    capas.extend(resolver_carpeta_de_mod(mods_dir, mod) for mod in read_enabled_mods(carpeta / "modlist.txt"))
    for indice, capa in enumerate(capas):
        if capa is None or not capa.is_dir():
            continue
        with os.scandir(capa) as entradas:
            plugins = []
            tiene_skse = False
            for entrada in entradas:
                nombre = entrada.name.lower()
                if nombre == "skse":
                    tiene_skse = True
                if nombre.endswith(_PLUGINS) and entrada.is_file():
                    plugins.append((nombre, entrada.stat()))
            for nombre, info in sorted(plugins, key=lambda par: par[0]):
                _anotar(indice, nombre, info.st_size, info.st_mtime_ns)
        if tiene_skse:
            # Un INI cambia los mundos habilitados aunque su tamaño y fecha se conserven.
            for nombre in _AJUSTES_SKSE:
                ruta = _resolver_sin_enlaces(capa, ("SKSE", "Plugins", nombre))
                if ruta is None:
                    continue
                if nombre.endswith(".ini"):
                    rel = pathlib.PurePosixPath(ruta.relative_to(capa).as_posix())
                    _anotar(indice, nombre, _read_regular_file_beneath(capa, rel, allow_missing=False))
                else:
                    info = ruta.stat()
                    _anotar(indice, nombre, info.st_size, info.st_mtime_ns)
    return digest.hexdigest()


async def motivo_si_el_broker_no_puede_servir(broker: Any, install_root: pathlib.Path) -> str | None:
    """¿Por qué el broker rechazaría la corrida AHORA? ``None`` si puede. Misma regla que LOOT y DynDOLOD (H-6).

    La cuarentena va primero (es local y trae cómo salir) y se relee después de esperar al bridge, porque puede entrar
    durante la espera.
    """

    def _cuarentena() -> str | None:
        motivo = getattr(broker, "quarantine_reason", None)
        if not isinstance(motivo, str):
            return None
        return (
            f"La instancia de MO2 está en cuarentena: no se pudo comprobar que haya terminado un trabajo anterior "
            f"({motivo}). {como_liberar(install_root)}"
        )

    if (motivo := _cuarentena()) is not None:
        return motivo
    try:
        await broker.wait_until_ready()
    except VfsBrokerError as exc:
        return _cuarentena() or str(exc).strip() or "MO2 no está conectado con Sky-Claw: abrí MO2."
    return _cuarentena()


def modos_posibles(inventario: InventarioCache, *, hay_progreso_archivado: bool) -> tuple[GrassCacheMode, ...]:
    """Con qué ``mode`` se puede generar según lo que hay en ``overwrite/Grass`` (el contrato de arranque decide igual)."""
    if inventario.flag_progreso is not None or hay_progreso_archivado:
        return ("resume", "rebuild")
    return ("rebuild",) if inventario.tiene_cache else ("new",)


def resumir_mundos(mundos: Sequence[str]) -> str:
    """Los primeros mundos por nombre y cuántos más: la lista completa puede no entrar en el pedido de aprobación."""
    vistos = ", ".join(mundos[:_MUNDOS_A_LA_VISTA])
    resto = len(mundos) - _MUNDOS_A_LA_VISTA
    return f"{vistos} y {resto} más" if resto > 0 else vistos


def avisos_del_analisis(alcance: AlcanceDeGeneracion, zero_bounds: ZeroBoundReport) -> tuple[str, ...]:
    """Lo que conviene saber y no impide generar: mundos que quedan afuera y pastos con medidas en cero."""
    avisos = [
        f"No se genera pasto en {resumir_mundos(mundos)}: {motivo}."
        for mundos, motivo in (
            (alcance.sin_pasto_por_plugin, "tus plugins lo marcan sin pasto"),
            (alcance.sin_pasto_por_gch, "Grass Cache Helper NG lo apaga (ForceNoGrassWorlds)"),
            (alcance.salteados_por_ngio, "está en la lista de mundos salteados de tu GrassControl.ini"),
        )
        if mundos
    ]
    if zero_bounds.has_findings:
        plugins = sorted({f.winner_plugin for f in zero_bounds.findings}, key=str.lower)
        avisos.append(
            f"Hay {len(zero_bounds.findings)} pastos con las medidas en cero ({resumir_mundos(plugins)}). El Skyrim "
            "original ya trae ocho así y se generan igual; si a una zona le falta pasto, empezá por mirar esos plugins."
        )
    return tuple(avisos)
