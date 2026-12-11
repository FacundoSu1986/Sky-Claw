"""Catálogo de BodySlide — outfits, grupos y presets como los ve el perfil de MO2 (PR 3a).

Es la ÚNICA pieza que puede respaldar las dos evidencias que hoy nadie produce y sin las que
ninguna corrida llega a ``SUCCESS`` (brief ``docs/design/specs/2026-12-04-bodyslide-pr3-brief.md``):

- ``preset_verified``: el preset existe una sola vez y declara el grupo que se construye (D-C);
- el manifiesto certificado: las mallas exactas que el grupo tiene que escribir y una procedencia
  ``catalogo:v1:<sha256>`` que cubre cada archivo usado y el mod que lo provee (D-A, D-B).

Este módulo no indexa el perfil, no lanza procesos y no escribe. Desde PR 3b-1 lo llama el
servicio antes del spawn: sus rutas son el manifiesto del runner y los obligatorios de la
publicación. Desde PR 3b-2a lo hace sobre la copia fija que BodySlide lee
(``bodyslide_copia.tomar_copia_fija``), y al final otra vez sobre la vista viva para detectar un
catálogo cambiado durante el build. Desde PR 3b-2b el servicio certifica sobre ESA copia: el
manifiesto con su procedencia y ``preset_verified`` (único productor, censo D-G). Recibe el índice de ganadores que resuelve
``sky_claw.local.mo2.ganadores`` —la única respuesta del repo a «qué mod gana esta ruta»— y lee
SOLO los archivos ganadores. También informa las carpetas de ``ShapeData`` que lee cada grupo
(``Catalogo.carpetas_de_datos``), que la copia tiene que llevar.

Fuentes verificadas (ousnius/BodySlide-and-Outfit-Studio, commit
99103c3b52fff84beeb7a7bb2aab0bad2b5d4250, tag v6.2.0, el mismo que cita ``bodyslide_headless``):

* ``BodySlideApp::LoadSliderSets`` (``src/bodyslide/BodySlideAppOutfits.cpp``): recorre
  ``SliderSets`` en profundidad (``wxDir::GetAllFiles``) buscando ``*.osp`` y ``*.xml``; un nombre
  repetido se queda con el PRIMER archivo leído y un archivo que no parsea se saltea. El orden de
  lectura es el del sistema de archivos: acá un nombre repetido o un archivo roto FALLAN CERRADO,
  porque no hay orden que certificar.
* ``SliderSet::LoadSliderSet`` (``src/components/SliderSet.cpp``): raíz ``<SliderSetInfo>``;
  ``<OutputPath>``, ``<OutputFile GenWeights PreventMorphFile>``, ``GenWeights`` vale ``true`` si
  falta. Los outfits se declaran con ``<SliderSet>`` o ``<SliderSetAddOn>`` (``IsSliderSetElement``);
  el add-on y el set con ``<BaseProject>`` dependen de su base. ``GetOutputFilePath`` = ``OutputPath + sep +
  OutputFile``; con pesos se escriben ``_0.nif`` y ``_1.nif`` y sin pesos ``.nif``
  (``src/bodyslide/BodySlideAppBuild.cpp``).
* ``SliderSetGroupCollection::LoadGroups`` (``src/components/SliderGroup.cpp``): ``<SliderGroups>``
  en profundidad; el mismo grupo en varios archivos SUMA sus miembros (``MergeMembers``). El build
  por ``-g`` toma los outfits cargados que pertenecen al grupo, comparando el nombre exacto.
* ``PresetCollection::LoadPresetFile`` (``src/components/SliderPresets.cpp``): ``<SliderPresets>``
  con ``<Preset name set><Group name/>``; un nombre repetido se queda con el primero leído.

**Lo que NO hace:** no predice ``.tri`` (depende de ``-tri``, de ``PreventMorphFile`` y de que el
set tenga morfos: 3a no lo afirma), no resuelve conflictos (los informa: elegir ganador es PR 3c)
y no soporta add-ons ni sets con base (sus mallas dependen de la base: fallan cerrado). La vista es la
ESTRUCTURAL de ``ganadores``; que USVFS la mapee igual lo prueba el canary del broker.
"""

from __future__ import annotations

import hashlib
import pathlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final

import defusedxml.ElementTree as DefusedElementTree
from defusedxml import DefusedXmlException

from sky_claw.local.mo2.ganadores import GanadorDeRuta, GanadoresDelPerfil

__all__ = [
    "CODIGOS_DE_CATALOGO",
    "PREFIJO_DE_PROCEDENCIA",
    "RAIZ_VIRTUAL_DE_BODYSLIDE",
    "TOPE_DE_BYTES_POR_DEFECTO",
    "Catalogo",
    "CatalogoError",
    "ConflictoDeClave",
    "ConflictoInterno",
    "PresetDeclarado",
    "SalidasDeGrupo",
    "SliderSetDeclarado",
    "construir_catalogo",
]

#: Raíz Data-relativa de BodySlide en un perfil de MO2: el prefijo con el que el servicio (PR 3b)
#: indexa los ganadores.
RAIZ_VIRTUAL_DE_BODYSLIDE: Final = "CalienteTools/BodySlide"

#: Versión del esquema de procedencia: cambiar qué cubre el hash obliga a cambiar la versión.
PREFIJO_DE_PROCEDENCIA: Final = "catalogo:v1:"

#: Tope por archivo. Un ``.osp`` real con cientos de sliders pesa decenas de KB; pasar el tope es
#: un archivo que no se lee a medias.
TOPE_DE_BYTES_POR_DEFECTO: Final[int] = 8 * 1024 * 1024

#: Vocabulario cerrado de fallos. El servicio de PR 3b traduce cada uno; un código nuevo rompe el
#: ancla de igualdad del test hasta que se decide su traducción.
CODIGOS_DE_CATALOGO: Final[frozenset[str]] = frozenset(
    {
        "ARCHIVO_ILEGIBLE",
        "ARCHIVO_DEMASIADO_GRANDE",
        "XML_INVALIDO",
        "ATRIBUTO_INVALIDO",
        "NOMBRE_INVALIDO",
        "SET_DUPLICADO",
        "SALIDA_NO_DECLARADA",
        "SALIDA_INVALIDA",
        "ADDON_NO_SOPORTADO",
        "GRUPO_INEXISTENTE",
        "GRUPO_SIN_OUTFITS",
        "DATAFOLDER_INVALIDO",
        "DATAFOLDER_NO_DECLARADO",
        "SOURCEFILE_INVALIDO",
    }
)

_CARPETA_DE_SETS: Final = "SliderSets"
_CARPETA_DE_GRUPOS: Final = "SliderGroups"
_CARPETA_DE_PRESETS: Final = "SliderPresets"

_RAIZ_POR_CARPETA: Final[Mapping[str, str]] = {
    _CARPETA_DE_SETS: "SliderSetInfo",
    _CARPETA_DE_GRUPOS: "SliderGroups",
    _CARPETA_DE_PRESETS: "SliderPresets",
}

#: Extensiones que upstream lee por carpeta (``*.osp`` solo en sets).
_EXTENSIONES_POR_CARPETA: Final[Mapping[str, tuple[str, ...]]] = {
    _CARPETA_DE_SETS: (".osp", ".xml"),
    _CARPETA_DE_GRUPOS: (".xml",),
    _CARPETA_DE_PRESETS: (".xml",),
}

#: Elementos que upstream carga como outfit (``SliderSet.cpp``, ``IsSliderSetElement``). Un elemento que
#: el catálogo no reconociera desaparecería en silencio del grupo: el manifiesto quedaría incompleto.
ELEMENTOS_DE_OUTFIT: Final = frozenset({"SliderSet", "SliderSetAddOn"})

_ENTERO_INICIAL: Final = re.compile(r"\s*([+-]?\d+)")
_VERDADEROS: Final = frozenset({"true", "1"})
_FALSOS: Final = frozenset({"false", "0"})


class CatalogoError(Exception):
    """El catálogo no permite afirmar lo que se le pregunta; ``codigo`` pertenece a ``CODIGOS_DE_CATALOGO``."""

    def __init__(self, codigo: str, mensaje: str) -> None:
        if codigo not in CODIGOS_DE_CATALOGO:
            raise ValueError(f"código de catálogo desconocido: {codigo!r}")
        super().__init__(f"{codigo}: {mensaje}")
        self.codigo = codigo
        self.mensaje = mensaje


@dataclass(frozen=True, slots=True)
class SliderSetDeclarado:
    """Un outfit tal como lo declara su ``.osp`` ganador."""

    nombre: str
    ruta_virtual: str
    output_path: str  #: con ``/``; vacío si el set no lo declara
    output_file: str  #: vacío si el set no lo declara
    gen_weights: bool
    prevent_morph_file: bool
    es_addon: bool
    #: Carpetas de ``ShapeData`` que el set lee (la suya y las de sus formas), con ``/``. Un ``""`` es
    #: una forma que usaría la carpeta del set cuando el set no declara ninguna (PR 3b-2a).
    carpetas_de_datos: tuple[str, ...] = ()
    #: ``<SourceFile>`` tal como lo declara el set (``None`` si no lo declara). Se valida al pedir las
    #: carpetas de un grupo que lo usa, no al cargar: upstream solo lee la entrada del set que construye.
    source_file: str | None = None
    #: ``<DataFolder>`` del set (``<SetFolder>`` en v0), con ``/``; vacío si el set no declara la suya. Sin
    #: ella ``GetInputFileName`` lee ``<SourceFile>`` de la raíz de ``ShapeData`` (review CodeRabbit #1097).
    carpeta_propia: str = ""
    #: ``OutputPath`` tal como lo declara el set, con separadores de Windows y sin normalizar (PR 4c-1b):
    #: es la mitad de la clave con la que upstream agrupa salidas y busca la ``OutputChoice``.
    output_path_de_upstream: str = ""

    @property
    def clave_de_salida(self) -> str:
        """La clave de upstream: ``ToOSSlashes(OutputPath) + "\\" + OutputFile`` (``GetSetOutputFilePath``).

        Upstream @ 99103c3b, ``SliderSet.cpp:1260-1276``. *NO_VERIFICADO:* si ``ElementText`` recorta
        espacios; acá se toma el texto recortado. Si la grafía no coincide, la marca «applied saved
        BuildSelection» falta y el veredicto falla cerrado (brief 4c, D-N6).
        """
        return f"{self.output_path_de_upstream}\\{self.output_file}"


@dataclass(frozen=True, slots=True)
class PresetDeclarado:
    nombre: str
    set_base: str | None
    grupos: tuple[str, ...]
    ruta_virtual: str


@dataclass(frozen=True, slots=True)
class ConflictoInterno:
    """Dos o más outfits del grupo escriben la misma malla (ruta ``.nif`` expandida, relativa a ``-t``)."""

    salida: str
    outfits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConflictoDeClave:
    """Dos o más outfits del grupo con la misma clave de salida de upstream, sin distinguir mayúsculas.

    BodySlide construye uno solo; una ``OutputChoice`` lo elige. ``grafias`` son las grafías distintas
    de la clave, en el orden en que aparecen los outfits: upstream retiene una que depende del orden de
    carga, así que la selección se escribe para todas (brief 4c, D-N2).
    """

    grafias: tuple[str, ...]
    outfits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SalidasDeGrupo:
    """Lo que un build por ``-g <grupo>`` tiene que escribir, relativo a ``-t``.

    ``nif`` lista cada malla una vez (con la grafía del primer outfit que la declara), ya expandida
    según los pesos de CADA outfit. Con ``conflictos`` no vacío no es certificable hasta que se elija
    ganador (PR 4).
    """

    grupo: str
    outfits: tuple[str, ...]
    nif: tuple[str, ...]
    conflictos: tuple[ConflictoInterno, ...]
    #: Malla (clave ``lower()``) → outfits del grupo que la escriben. Para nombrarlos en un
    #: ``CONFLICT_BETWEEN_GROUPS`` (PR 3c, D-E).
    autores: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: PR 4c-1b: choques que una ``OutputChoice`` resuelve (misma clave de upstream).
    conflictos_de_clave: tuple[ConflictoDeClave, ...] = ()
    #: PR 4c-1b: choques de malla entre outfits SIN una clave común: BodySlide los construye a los dos y
    #: ninguna elección saca al perdedor. No tienen salida (fail-closed).
    choques_sin_clave_comun: tuple[ConflictoInterno, ...] = ()
    #: PR 4c-1b: las mallas de cada outfit, para esperar solo las del ganador de cada choque de clave.
    mallas_por_outfit: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


class Catalogo:
    """El catálogo resuelto: sets, grupos y presets ganadores, y la procedencia que los cubre."""

    def __init__(
        self,
        *,
        sets: tuple[SliderSetDeclarado, ...],
        grupos: Mapping[str, tuple[str, ...]],
        presets: tuple[PresetDeclarado, ...],
        fuentes: tuple[tuple[str, str, str], ...],
    ) -> None:
        self._sets = sets
        self._grupos = dict(grupos)
        self._presets = presets
        self._fuentes = fuentes
        cuerpo = "\n".join("\t".join(fuente) for fuente in fuentes).encode("utf-8")
        self._procedencia = PREFIJO_DE_PROCEDENCIA + hashlib.sha256(cuerpo).hexdigest()

    @property
    def procedencia(self) -> str:
        """``catalogo:v1:<sha256>`` sobre ``(ruta virtual, mod ganador, sha256)`` de cada archivo leído."""
        return self._procedencia

    @property
    def fuentes(self) -> tuple[tuple[str, str, str], ...]:
        """Los archivos que cubre la procedencia, ordenados por ruta virtual (sin mayúsculas)."""
        return self._fuentes

    @property
    def sets(self) -> tuple[SliderSetDeclarado, ...]:
        return self._sets

    def salidas_de_grupo(self, grupo: str) -> SalidasDeGrupo:
        """Las mallas que ``-g <grupo>`` tiene que escribir; falla cerrado si no se pueden afirmar."""
        miembros = self._grupos.get(grupo)
        if miembros is None:
            raise CatalogoError(
                "GRUPO_INEXISTENTE", f"ningún archivo de {_CARPETA_DE_GRUPOS} declara el grupo {grupo!r}"
            )
        pertenecen = frozenset(miembros)
        outfits = tuple(s for s in self._sets if s.nombre in pertenecen)
        if not outfits:
            raise CatalogoError(
                "GRUPO_SIN_OUTFITS", f"el grupo {grupo!r} no tiene ningún outfit cargado: el build no construiría nada"
            )
        # El choque se mide sobre la malla EXPANDIDA (con su sufijo de peso), no sobre la salida declarada:
        # «body» con pesos y «body_0» sin pesos escriben el mismo body_0.nif.
        por_malla: dict[str, tuple[str, list[str]]] = {}
        por_clave: dict[str, tuple[list[str], list[str]]] = {}
        mallas_por_outfit: dict[str, tuple[str, ...]] = {}
        clave_de: dict[str, str] = {}
        for outfit in outfits:
            if outfit.es_addon:
                raise CatalogoError(
                    "ADDON_NO_SOPORTADO",
                    f"el outfit {outfit.nombre!r} es un add-on o hereda de una base: sus mallas no se derivan solo del set",
                )
            if not outfit.output_path or not outfit.output_file:
                raise CatalogoError(
                    "SALIDA_NO_DECLARADA",
                    f"el outfit {outfit.nombre!r} ({outfit.ruta_virtual}) no declara OutputPath y OutputFile",
                )
            salida = f"{outfit.output_path}/{outfit.output_file}"
            mallas = [f"{salida}_0.nif", f"{salida}_1.nif"] if outfit.gen_weights else [f"{salida}.nif"]
            mallas_por_outfit[outfit.nombre] = tuple(mallas)
            clave = outfit.clave_de_salida
            clave_de[outfit.nombre] = clave.lower()
            grafias, autores_de_clave = por_clave.setdefault(clave.lower(), ([], []))
            if clave not in grafias:
                grafias.append(clave)
            autores_de_clave.append(outfit.nombre)
            for malla in mallas:
                declarantes = por_malla.setdefault(malla.lower(), (malla, []))[1]
                if outfit.nombre not in declarantes:
                    declarantes.append(outfit.nombre)
        conflictos = tuple(
            ConflictoInterno(salida=malla, outfits=tuple(declarantes))
            for malla, declarantes in por_malla.values()
            if len(declarantes) > 1
        )
        return SalidasDeGrupo(
            grupo=grupo,
            outfits=tuple(o.nombre for o in outfits),
            nif=tuple(malla for malla, _ in por_malla.values()),
            conflictos=conflictos,
            autores={clave: tuple(declarantes) for clave, (_, declarantes) in por_malla.items()},
            conflictos_de_clave=tuple(
                ConflictoDeClave(grafias=tuple(grafias), outfits=tuple(autores_de_clave))
                for grafias, autores_de_clave in por_clave.values()
                if len(autores_de_clave) > 1
            ),
            choques_sin_clave_comun=tuple(c for c in conflictos if len({clave_de[outfit] for outfit in c.outfits}) > 1),
            mallas_por_outfit=mallas_por_outfit,
        )

    def carpetas_de_datos(self, grupo: str) -> tuple[str, ...]:
        """Las carpetas de ``ShapeData`` que lee ``-g <grupo>``, sin repetir (clave ``lower()``) y ordenadas.

        Es lo que la copia fija de PR 3b-2a tiene que llevar además del catálogo: BodySlide lee
        ``<ProjectPath>/ShapeData/<carpeta>/...``. Falla cerrado si un outfit no declara carpeta.
        """
        salidas = self.salidas_de_grupo(grupo)  # mismas precondiciones: grupo, outfits y add-ons
        pertenecen = frozenset(salidas.outfits)
        carpetas: dict[str, str] = {}
        for outfit in self._sets:
            if outfit.nombre not in pertenecen:
                continue
            if not outfit.carpetas_de_datos or "" in outfit.carpetas_de_datos:
                raise CatalogoError(
                    "DATAFOLDER_NO_DECLARADO",
                    f"el outfit {outfit.nombre!r} ({outfit.ruta_virtual}) no declara la carpeta de ShapeData que lee",
                )
            if outfit.source_file:
                _exigir_fuente_dentro_de_la_carpeta(outfit.source_file, outfit.ruta_virtual, outfit.nombre)
                if not outfit.carpeta_propia:
                    # Las carpetas de las formas no cubren la raíz de ShapeData, que la copia no lleva.
                    raise CatalogoError(
                        "SOURCEFILE_INVALIDO",
                        f"{outfit.ruta_virtual}: el outfit {outfit.nombre!r} declara SourceFile sin DataFolder "
                        "propia: BodySlide leería la malla de la raíz de ShapeData, fuera de la copia",
                    )
            for carpeta in outfit.carpetas_de_datos:
                carpetas.setdefault(carpeta.lower(), carpeta)
        return tuple(carpetas[clave] for clave in sorted(carpetas))

    def grupos(self) -> tuple[str, ...]:
        """Los grupos que declara el catálogo, sin repetir y ordenados (PR 4b2b: la lista de la vista)."""
        return tuple(sorted(self._grupos, key=lambda nombre: (nombre.lower(), nombre)))

    def preset_verificado(self, nombre: str, grupo: str) -> bool:
        """``True`` solo si el preset existe UNA vez en el perfil y declara *grupo* (D-C del brief)."""
        candidatos = [p for p in self._presets if p.nombre == nombre]
        return len(candidatos) == 1 and grupo in candidatos[0].grupos

    def presets_verificados(self, grupo: str) -> tuple[str, ...]:
        """Los presets que :meth:`preset_verificado` acepta para *grupo*, sin repetir y ordenados (D-J, PR 4b1).

        Usa el MISMO criterio que la verificación de la corrida: lo que esta lista ofrece es lo que la
        corrida aceptaría sobre una copia con el mismo catálogo.
        """
        nombres = {p.nombre for p in self._presets if self.preset_verificado(p.nombre, grupo)}
        return tuple(sorted(nombres, key=lambda nombre: (nombre.lower(), nombre)))


def construir_catalogo(
    ganadores: GanadoresDelPerfil,
    *,
    raiz_virtual: str = RAIZ_VIRTUAL_DE_BODYSLIDE,
    tope_de_bytes: int = TOPE_DE_BYTES_POR_DEFECTO,
) -> Catalogo:
    """Lee los archivos ganadores de ``SliderSets``, ``SliderGroups`` y ``SliderPresets``.

    Args:
        ganadores: índice del perfil indexado con ``prefijo=raiz_virtual``.
        raiz_virtual: raíz Data-relativa de BodySlide.
        tope_de_bytes: tope por archivo.

    Raises:
        CatalogoError: archivo ilegible, demasiado grande o inválido, o un outfit repetido.
    """
    if isinstance(tope_de_bytes, bool) or not isinstance(tope_de_bytes, int) or tope_de_bytes < 1:
        raise ValueError(f"el tope de bytes debe ser un entero positivo, no {tope_de_bytes!r}")
    por_carpeta = _archivos_por_carpeta(ganadores, raiz_virtual)
    fuentes: list[tuple[str, str, str]] = []
    raices: dict[str, list[tuple[GanadorDeRuta, ET.Element]]] = {carpeta: [] for carpeta in _RAIZ_POR_CARPETA}
    for carpeta, archivos in por_carpeta.items():
        for ganador in archivos:
            contenido = _leer(ganador.archivo, ganador.ruta_virtual, tope_de_bytes)
            fuentes.append((ganador.ruta_virtual, ganador.capa, hashlib.sha256(contenido).hexdigest()))
            raices[carpeta].append((ganador, _parsear(contenido, ganador.ruta_virtual, _RAIZ_POR_CARPETA[carpeta])))
    fuentes.sort(key=lambda fuente: fuente[0].lower())
    return Catalogo(
        sets=_sets(raices[_CARPETA_DE_SETS]),
        grupos=_grupos(raices[_CARPETA_DE_GRUPOS]),
        presets=_presets(raices[_CARPETA_DE_PRESETS]),
        fuentes=tuple(fuentes),
    )


def _archivos_por_carpeta(ganadores: GanadoresDelPerfil, raiz_virtual: str) -> dict[str, list[GanadorDeRuta]]:
    """Los ganadores de cada carpeta del catálogo, en el orden estable del índice (ruta sin mayúsculas)."""
    raiz = raiz_virtual.replace("\\", "/").strip("/")
    vistos: set[str] = set()
    por_carpeta: dict[str, list[GanadorDeRuta]] = {}
    for carpeta, extensiones in _EXTENSIONES_POR_CARPETA.items():
        prefijo = f"{raiz}/{carpeta}/".lower()
        elegidos: list[GanadorDeRuta] = []
        for extension in extensiones:
            for ganador in ganadores.con_sufijo(extension):
                clave = ganador.ruta_virtual.lower()
                if clave.startswith(prefijo) and clave not in vistos:
                    vistos.add(clave)
                    elegidos.append(ganador)
        elegidos.sort(key=lambda g: g.ruta_virtual.lower())
        por_carpeta[carpeta] = elegidos
    return por_carpeta


def _leer(archivo: pathlib.Path, ruta_virtual: str, tope: int) -> bytes:
    try:
        with archivo.open("rb") as fh:
            contenido = fh.read(tope + 1)
    except OSError as exc:
        raise CatalogoError("ARCHIVO_ILEGIBLE", f"no se pudo leer {ruta_virtual}: {exc}") from exc
    if len(contenido) > tope:
        raise CatalogoError("ARCHIVO_DEMASIADO_GRANDE", f"{ruta_virtual} supera el tope de {tope} bytes")
    return contenido


def _parsear(contenido: bytes, ruta_virtual: str, raiz_esperada: str) -> ET.Element:
    # ``defusedxml`` y no la stdlib (Bandit B314): son archivos de mods de terceros.
    try:
        raiz: ET.Element = DefusedElementTree.fromstring(
            contenido, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    # ``LookupError``: la declaración XML nombra una codificación que Python no conoce.
    except (ET.ParseError, DefusedXmlException, LookupError, ValueError) as exc:
        raise CatalogoError("XML_INVALIDO", f"{ruta_virtual} no es XML válido: {exc}") from exc
    if raiz.tag != raiz_esperada:
        raise CatalogoError("XML_INVALIDO", f"{ruta_virtual}: la raíz es <{raiz.tag}>, se esperaba <{raiz_esperada}>")
    return raiz


def _nombre(elemento: ET.Element, ruta_virtual: str, que: str) -> str:
    nombre = elemento.get("name")
    if nombre is None or not nombre or "\x00" in nombre:
        raise CatalogoError("NOMBRE_INVALIDO", f"{ruta_virtual}: un <{que}> sin nombre válido")
    return nombre


def _booleano(elemento: ET.Element | None, atributo: str, defecto: bool, ruta_virtual: str) -> bool:
    if elemento is None:
        return defecto
    valor = elemento.get(atributo)
    if valor is None:
        return defecto
    normalizado = valor.strip().lower()
    if normalizado in _VERDADEROS:
        return True
    if normalizado in _FALSOS:
        return False
    raise CatalogoError("ATRIBUTO_INVALIDO", f"{ruta_virtual}: {atributo}={valor!r} no es un booleano")


def _texto(elemento: ET.Element | None) -> str:
    return (elemento.text or "").strip() if elemento is not None else ""


def _exigir_ruta_relativa(path: str, ruta_virtual: str, nombre: str) -> str:
    """``OutputPath`` normalizado a ``/``; rechaza lo que saldría del destino (``-t``)."""
    normalizada = path.replace("\\", "/")
    if normalizada.startswith("/") or ":" in normalizada or "\x00" in normalizada:
        raise CatalogoError(
            "SALIDA_INVALIDA", f"{ruta_virtual}: el outfit {nombre!r} declara una salida absoluta: {path!r}"
        )
    partes = normalizada.rstrip("/").split("/")
    # Windows descarta el punto o el espacio final de una carpeta («armor.» es «armor»): dos
    # grafías del mismo destino escaparían a la detección de choques, así que se rechazan.
    if any(p in ("", ".", "..") or p.endswith((".", " ")) for p in partes):
        raise CatalogoError(
            "SALIDA_INVALIDA", f"{ruta_virtual}: el outfit {nombre!r} declara una salida inválida: {path!r}"
        )
    return "/".join(partes)


def _exigir_nombre_de_archivo(archivo: str, ruta_virtual: str, nombre: str) -> str:
    if any(c in archivo for c in "/\\:\x00") or archivo in (".", ".."):
        raise CatalogoError(
            "SALIDA_INVALIDA", f"{ruta_virtual}: el outfit {nombre!r} declara un OutputFile inválido: {archivo!r}"
        )
    return archivo


def _exigir_carpeta_de_datos(carpeta: str, ruta_virtual: str, nombre: str) -> str:
    """Carpeta de ``ShapeData`` normalizada a ``/``; rechaza lo que saldría de ``ShapeData``."""
    normalizada = carpeta.strip().replace("\\", "/").rstrip("/")
    partes = normalizada.split("/")
    if (
        normalizada.startswith("/")
        or ":" in normalizada
        or "\x00" in normalizada
        or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in partes)
    ):
        raise CatalogoError(
            "DATAFOLDER_INVALIDO",
            f"{ruta_virtual}: el outfit {nombre!r} declara una carpeta de ShapeData inválida: {carpeta!r}",
        )
    return normalizada


def _exigir_fuente_dentro_de_la_carpeta(fuente: str, ruta_virtual: str, nombre: str) -> None:
    """``GetInputFileName`` = ``ShapeData/<carpeta del set>/<SourceFile>`` sin validar (PR 3b-2b).

    Un ``SourceFile`` absoluto, con ``:`` o con ``..`` haría que BodySlide leyera la malla de entrada
    fuera de la carpeta copiada: lo certificado ya no sería lo que BodySlide leyó (review CodeRabbit #1092).
    """
    if not fuente:
        return  # vacío equivale a no declararlo, como en upstream
    normalizada = fuente.replace("\\", "/")
    partes = normalizada.split("/")
    if (
        normalizada.startswith("/")
        or ":" in normalizada
        or "\x00" in normalizada
        or any(p in ("", ".", "..") or p.endswith((".", " ")) for p in partes)
    ):
        raise CatalogoError(
            "SOURCEFILE_INVALIDO",
            f"{ruta_virtual}: el outfit {nombre!r} declara un SourceFile que sale de su carpeta: {fuente!r}",
        )


def _carpeta_del_set(elemento: ET.Element, version: int, ruta_virtual: str, nombre: str) -> str:
    """La carpeta propia del set (``<DataFolder>``, ``<SetFolder>`` en v0), validada; vacía si no la declara."""
    del_set = _texto(elemento.find("DataFolder" if version >= 1 else "SetFolder"))
    return _exigir_carpeta_de_datos(del_set, ruta_virtual, nombre) if del_set else ""


def _carpetas_de_datos(elemento: ET.Element, version: int, ruta_virtual: str, nombre: str) -> tuple[str, ...]:
    """La carpeta del set y las de sus formas, como las resuelve ``SliderSet::LoadSliderSet``."""
    propia = _carpeta_del_set(elemento, version, ruta_virtual, nombre)
    carpetas: list[str] = []
    formas = elemento.findall("Shape" if version >= 1 else "BaseShapeName")
    for forma in formas:
        declaradas = forma.get("DataFolder")
        if declaradas is None:
            carpetas.append(propia)  # vacía si el set no declara: la decide ``carpetas_de_datos``
            continue
        carpetas.extend(_exigir_carpeta_de_datos(c, ruta_virtual, nombre) for c in declaradas.split(";"))
    if propia:
        # ``ResolveSliderDataFile`` resuelve los datos LOCALES de los sliders contra la carpeta del set,
        # aunque cada forma declare la suya (review Codex #1092): la carpeta del set entra siempre.
        carpetas.append(propia)
    return tuple(dict.fromkeys(carpetas))


def _version(raiz: ET.Element) -> int:
    """``root->IntAttribute("version")`` de TinyXML-2: el entero inicial (``%d``), o 0 si no lo hay."""
    coincidencia = _ENTERO_INICIAL.match(raiz.get("version") or "")
    return int(coincidencia.group(1)) if coincidencia else 0


def _sets(raices: Iterable[tuple[GanadorDeRuta, ET.Element]]) -> tuple[SliderSetDeclarado, ...]:
    sets: list[SliderSetDeclarado] = []
    vistos: dict[str, str] = {}
    for ganador, raiz in raices:
        version = _version(raiz)
        for elemento in raiz:
            if elemento.tag not in ELEMENTOS_DE_OUTFIT:
                continue
            nombre = _nombre(elemento, ganador.ruta_virtual, elemento.tag)
            clave = nombre.lower()  # upstream selecciona outfits sin distinguir mayúsculas
            if clave in vistos:
                raise CatalogoError(
                    "SET_DUPLICADO",
                    f"el outfit {nombre!r} está en {vistos[clave]} y en {ganador.ruta_virtual}: "
                    "BodySlide usaría el primero que lea, y ese orden no es estable",
                )
            vistos[clave] = ganador.ruta_virtual
            salida = elemento.find("OutputFile")
            path = _texto(elemento.find("OutputPath"))
            archivo = _texto(salida)
            sets.append(
                SliderSetDeclarado(
                    nombre=nombre,
                    ruta_virtual=ganador.ruta_virtual,
                    output_path=_exigir_ruta_relativa(path, ganador.ruta_virtual, nombre) if path else "",
                    output_file=_exigir_nombre_de_archivo(archivo, ganador.ruta_virtual, nombre) if archivo else "",
                    output_path_de_upstream=path.replace("/", "\\"),
                    gen_weights=_booleano(salida, "GenWeights", True, ganador.ruta_virtual),
                    prevent_morph_file=_booleano(salida, "PreventMorphFile", False, ganador.ruta_virtual),
                    # <SliderSetAddOn> es el add-on de upstream. Un <SliderSet> con <BaseProject> hereda de
                    # su base (también la salida), así que sus mallas tampoco se derivan solo del set.
                    es_addon=elemento.tag == "SliderSetAddOn" or elemento.find("BaseProject") is not None,
                    carpetas_de_datos=_carpetas_de_datos(elemento, version, ganador.ruta_virtual, nombre),
                    carpeta_propia=_carpeta_del_set(elemento, version, ganador.ruta_virtual, nombre),
                    source_file=None if (fuente := elemento.find("SourceFile")) is None else _texto(fuente),
                )
            )
    return tuple(sets)


def _grupos(raices: Iterable[tuple[GanadorDeRuta, ET.Element]]) -> dict[str, tuple[str, ...]]:
    grupos: dict[str, list[str]] = {}
    for ganador, raiz in raices:
        for elemento in raiz.findall("Group"):
            nombre = _nombre(elemento, ganador.ruta_virtual, "Group")
            miembros = grupos.setdefault(nombre, [])
            for miembro in elemento.findall("Member"):
                nombre_del_miembro = _nombre(miembro, ganador.ruta_virtual, "Member")
                if nombre_del_miembro not in miembros:
                    miembros.append(nombre_del_miembro)
    return {nombre: tuple(miembros) for nombre, miembros in grupos.items()}


def _presets(raices: Iterable[tuple[GanadorDeRuta, ET.Element]]) -> tuple[PresetDeclarado, ...]:
    presets: list[PresetDeclarado] = []
    for ganador, raiz in raices:
        for elemento in raiz.findall("Preset"):
            nombre = elemento.get("name")
            if not nombre:
                continue  # upstream lo ignora: un preset sin nombre no se puede pedir con -p
            grupos = tuple(g.get("name") or "" for g in elemento.findall("Group") if g.get("name"))
            presets.append(
                PresetDeclarado(
                    nombre=nombre, set_base=elemento.get("set"), grupos=grupos, ruta_virtual=ganador.ruta_virtual
                )
            )
    return tuple(presets)
