"""Qué dijo SKSE al arrancar el juego: versión, hora de inicio y qué DLL aceptó o rechazó.

La cabecera trae la versión del juego empaquetada en 32 bits y la **hora de inicio** como ``FILETIME`` de Windows, que es UTC::

    SKSE64 runtime: initialize (version = 2.2.6 01064920 01DC7B1627B5E000, os = 6.2 (9200))

Esa hora es la que permite saber si un crash es de la última partida, sin suponer cuándo se reescribe el archivo ni confiar en su fecha.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final

from sky_claw.local.crash_juego.modelos import PluginDeSkse, SesionDeSkse

__all__ = ["interpretar_skse_log"]

#: Con esto empieza cada corrida. Se busca aparte de la cabecera: aunque el resto no se entienda, lo anterior ya es de otra.
_ARRANQUE: Final = "runtime: initialize"
_COMIENZOS: Final = (f"SKSE64 {_ARRANQUE}", f"SKSEVR {_ARRANQUE}")
#: El nombre que eligió un mod, entero: lo cierran la comilla o la versión. Adentro puede decir cualquier cosa, también un arranque.
_NOMBRE_DE_UN_MOD: Final = re.compile(r'(?:loading )?plugin .*(?:"|[0-9A-Fa-f]{8}\) )')
#: Si más adelante vuelve a decir ``SKSE`` hay otra corrida pegada a esta, y lo que sigue ya no es de acá.
_CABECERA: Final = re.compile(
    r"SKSE(64|VR) runtime: initialize \(version = (\d{1,4}(?:\.\d{1,4}){1,3}) ([0-9A-Fa-f]{8}) ([0-9A-Fa-f]{16}),(?!.*SKSE)"
)
#: Así anuncia SKSE con qué DLL sigue, y así dice qué pasó con ella.
_ANUNCIOS: Final = ("checking plugin ", "loading plugin ")
_RESULTADOS: Final = ("plugin ", "couldn't load plugin ")
#: Empieza como un resultado y no es uno.
_LA_CARPETA: Final = "plugin directory = "
#: Uno o miles dicen lo mismo: ahí falta texto. Es lo que deja un corte de luz donde no se llegó a escribir.
_NULOS: Final = re.compile("(\0)\0*")
#: SKSE no escribe renglones tan largos: es un pedazo roto. Solo se mira si adentro arrancó otra corrida.
_TOPE_DE_UN_RENGLON: Final = 4_096
#: ``plugin X.dll (00000001 Nombre 01020010) estado 0 (handle 4)``. El nombre lo elige el mod y puede traer paréntesis y hasta
#: algo igual a una versión: por eso se busca dónde termina el DLL y dónde termina la **última** versión, en vez de describir la línea
#: con una sola expresión.
_FIN_DE_LA_DLL: Final = re.compile(r"\.dll \((?=[0-9A-Fa-f]{8} )", re.IGNORECASE)
_HASTA_LA_VERSION: Final = re.compile(r".*[0-9A-Fa-f]{8}\) ")
#: El número antes de ``(handle N)`` es un código de error: el cero no dice nada, cualquier otro se conserva.
_COLA: Final = re.compile(r"(?: 0)? \(handle \d{1,9}\)$")
_NO_SE_PUDO_CARGAR: Final = re.compile(r"couldn't load plugin (.{1,400}?\.dll) (\(Error \d{1,10}\))", re.IGNORECASE)
#: No es una falla: la DLL no usa SKSE, y Windows puede haberla cargado igual.
_NO_ES_DE_SKSE: Final = re.compile(r"plugin (.{1,400}?\.dll) (does not appear to be an SKSE.*)", re.IGNORECASE)
_CARGADO: Final = "loaded correctly"

_EPOCA_DE_FILETIME: Final = datetime(1601, 1, 1, tzinfo=UTC)
#: Salida de Skyrim SE: una hora anterior no es una hora, es otro dato leído como si lo fuera.
_PRIMER_INICIO_POSIBLE: Final = datetime(2016, 10, 28, tzinfo=UTC)

#: Versión de SKSE, versión del juego, si es VR e inicio.
_Cabecera = tuple[str, str, bool, datetime]


def interpretar_skse_log(lineas: Sequence[str]) -> SesionDeSkse | None:
    """La **última** corrida registrada, o ``None`` si ninguna cabecera es creíble.

    No está confirmado si SKSE reescribe el archivo en cada arranque o le agrega al final: tomar la última sirve en los dos casos.

    *lineas* es el texto partido en cada salto de línea, así que la última está vacía. Si no, quedó a medio escribir.
    """
    sesion: _Cabecera | None = None
    plugins: list[PluginDeSkse] = []
    falta_algo = False
    # SKSE recién arrancó, o anunció una DLL, y todavía no dijo qué pasó con ninguna: si el log termina así, puede faltarle el final.
    pendiente = False
    for numero, linea, esta_entera in _partes(lineas):
        if linea == "\0":
            falta_algo = True
        elif _empieza_una_corrida(linea):
            sesion, plugins, falta_algo, pendiente = _interpretar_cabecera(linea), [], False, True
        elif _empieza_con(linea, _RESULTADOS) and not linea.startswith(_LA_CARPETA):
            pendiente = False
            if esta_entera and (plugin := _interpretar_plugin(numero, linea)):
                plugins.append(plugin)
            else:
                falta_algo = True
        elif _empieza_con(linea, _ANUNCIOS):
            pendiente = True
    if sesion is None:
        return None
    version_de_skse, version_del_juego, vr, inicio = sesion
    return SesionDeSkse(
        version_de_skse=version_de_skse,
        version_del_juego=version_del_juego,
        vr=vr,
        inicio=inicio,
        plugins=tuple(plugins),
        recortado=falta_algo or pendiente,
    )


def _partes(lineas: Sequence[str]) -> Iterator[tuple[int, str, bool]]:
    """Cada línea con su número y si está entera. Donde falta texto la corta, y en ese lugar da un nulo.

    Lo que sigue a los nulos se escribió después: puede ser otra corrida, pegada a lo que quedó de la anterior.
    """
    for numero, linea in enumerate(lineas, start=1):
        esta_entera = "\0" not in linea and len(linea) <= _TOPE_DE_UN_RENGLON and numero < len(lineas)
        for parte in _NULOS.split(linea):
            yield numero, parte.strip(" \t\r"), esta_entera
            if len(parte) > _TOPE_DE_UN_RENGLON:
                yield numero, "\0", False


def _empieza_una_corrida(linea: str) -> bool:
    """Aunque la cabecera esté cortada, en la letra que sea, o pegada a un renglón que quedó por la mitad."""
    nombre = _NOMBRE_DE_UN_MOD.match(linea, 0, _TOPE_DE_UN_RENGLON)
    sin_el_nombre = linea if nombre is None else linea[nombre.end() :]
    return _ARRANQUE in sin_el_nombre or _empieza_con(linea, _COMIENZOS)


def _empieza_con(linea: str, comienzos: tuple[str, ...]) -> bool:
    """Aunque se haya cortado antes de terminar de decirlo: ``couldn't load plug``."""
    return linea.startswith(comienzos) or (linea != "" and any(comienzo.startswith(linea) for comienzo in comienzos))


def _interpretar_cabecera(linea: str) -> _Cabecera | None:
    if (cabecera := _CABECERA.match(linea)) is None:
        return None
    if (inicio := _hora_de_inicio(int(cabecera[4], 16))) is None:
        return None
    return cabecera[2], _version_del_juego(int(cabecera[3], 16)), cabecera[1] == "VR", inicio


def _interpretar_plugin(numero: int, linea: str) -> PluginDeSkse | None:
    """Qué dijo SKSE de una DLL; ``None`` si el renglón está roto."""
    if fallo := _NO_SE_PUDO_CARGAR.match(linea):
        return PluginDeSkse(numero, _nombre_de_archivo(fallo[1]), False, f"couldn't load plugin {fallo[2]}")
    if ajena := _NO_ES_DE_SKSE.match(linea):
        return PluginDeSkse(numero, _nombre_de_archivo(ajena[1]), False, ajena[2])
    if not linea.startswith("plugin ") or (fin := _FIN_DE_LA_DLL.search(linea)) is None:
        return None
    if (version := _HASTA_LA_VERSION.match(linea, fin.end())) is None:
        return None
    dll = _nombre_de_archivo(linea[len("plugin ") : fin.start() + len(".dll")])
    estado = _COLA.sub("", linea[version.end() :])
    if estado != _CARGADO and _CARGADO.startswith(estado):
        return None  # ``loaded corr``: está cortado. Darla por rechazada sería acusar a una DLL que cargó.
    return PluginDeSkse(numero, dll, estado.startswith(_CARGADO), estado)


def _nombre_de_archivo(ruta: str) -> str:
    # Las versiones viejas escriben la ruta entera, que puede llevar el usuario de Windows.
    return re.split(r"[\\/]", ruta)[-1]


def _version_del_juego(empaquetada: int) -> str:
    """``0x01064920`` → ``1.6.1170``: 8 bits, 8 bits, 12 bits y 4 bits, que solo se muestran si no son cero."""
    partes = [empaquetada >> 24, empaquetada >> 16 & 0xFF, empaquetada >> 4 & 0xFFF]
    if sub := empaquetada & 0xF:
        partes.append(sub)
    return ".".join(map(str, partes))


def _hora_de_inicio(filetime: int) -> datetime | None:
    try:
        inicio = _EPOCA_DE_FILETIME + timedelta(microseconds=filetime // 10)
    except OverflowError:
        return None
    return inicio if inicio >= _PRIMER_INICIO_POSIBLE else None
