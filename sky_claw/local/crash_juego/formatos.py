"""De las líneas de un crash log a datos: Crash Logger, Trainwreck y .NET Script Framework, para Skyrim SE y AE.

Los tres escriben lo mismo con otra forma: una cabecera, qué falló, y secciones. El formato se decide por la **cabecera** —el nombre del
archivo lo cambia cualquiera— y las formas aceptadas salen de logs públicos citados en el ADR 0021.

**Falla cerrado.** Lo último que se escribe es la prueba de que el log está entero, y cada formato dice qué es (``lo_ultimo``): la lista de
plugins o, en Trainwreck, que no la trae, la de DLL. Si falta, tiene un renglón roto o no cierra con lo demás que dice el propio log, la
lectura sale con ``motivo``. Una sección que no se conoce se saltea completa.

**Expresiones regulares.** El texto lo eligen los mods, así que la única repetición sin tope es la que cierra la expresión: ahí no hay
nada después que la obligue a probar de nuevo.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum, auto
from types import MappingProxyType
from typing import Final

from sky_claw.local.crash_juego.modelos import (
    CrashLog,
    DllDeSkse,
    Excepcion,
    LecturaDeCrash,
    Logger,
    Marco,
    MotivoInconcluso,
    ObjetoDelJuego,
    OrigenDeObjeto,
    PluginDelJuego,
    RutaDeArchivo,
    ScriptNombrado,
    Sistema,
    TextoDeLog,
)

__all__ = ["fecha_del_nombre", "interpretar_crash", "parece_crash_log"]

TOPE_DE_MARCOS: Final = 10
TOPE_DE_OBJETOS: Final = 64
TOPE_DE_RUTAS: Final = 64
TOPE_DE_SCRIPTS: Final = 256
_LINEAS_DE_CABECERA: Final = 40
_LARGO_DE_DETALLE: Final = 160
_LARGO_DE_NOMBRE: Final = 200


# --- Los tres formatos -----------------------------------------------------------------------------------------------


class _Parte(Enum):
    SISTEMA = auto()
    LLAMADAS = auto()
    RELEVANTES = auto()
    REGISTROS = auto()
    PILA = auto()
    MODULOS = auto()
    DLLS = auto()
    PLUGINS = auto()


@dataclass(frozen=True, slots=True)
class _Formato:
    logger: Logger
    version_del_logger: re.Pattern[str]
    version_del_juego: re.Pattern[str]
    #: Solo las que se usan. ``Plugins``, de .NET Script Framework, no figura: son los suyos y no los de SKSE.
    secciones: Mapping[str, _Parte]
    #: La que se escribe al final: si está entera, el log también. ``PLUGINS`` o, si el logger no los lista, ``DLLS``.
    lo_ultimo: _Parte


_VERSION: Final = r"(\d{1,5}(?:[.-]\d{1,5}){0,3})"
_FORMATOS: Final = (
    _Formato(
        logger=Logger.CRASH_LOGGER,
        version_del_logger=re.compile(rf"\bCrashLoggerSSE v{_VERSION}"),
        version_del_juego=re.compile(rf"\bSkyrim SSE v{_VERSION}"),
        secciones=MappingProxyType(
            {
                "SYSTEM SPECS": _Parte.SISTEMA,
                "PROBABLE CALL STACK": _Parte.LLAMADAS,
                "POSSIBLE RELEVANT OBJECTS": _Parte.RELEVANTES,
                "REGISTERS": _Parte.REGISTROS,
                "STACK": _Parte.PILA,
                "SKSE PLUGINS": _Parte.DLLS,
                "PLUGINS": _Parte.PLUGINS,
            }
        ),
        lo_ultimo=_Parte.PLUGINS,
    ),
    _Formato(
        logger=Logger.TRAINWRECK,
        version_del_logger=re.compile(rf"\btrainwreck v{_VERSION}"),
        version_del_juego=re.compile(rf"\bSkyrimSE v{_VERSION}"),
        secciones=MappingProxyType(
            {
                "SYSTEM SPECS": _Parte.SISTEMA,
                "PROBABLE CALL STACK": _Parte.LLAMADAS,
                "REGISTERS": _Parte.REGISTROS,
                "STACK": _Parte.PILA,
                "MODULES": _Parte.MODULOS,
                "SCRIPT EXTENDER PLUGINS": _Parte.DLLS,
            }
        ),
        lo_ultimo=_Parte.DLLS,
    ),
    _Formato(
        logger=Logger.NET_SCRIPT_FRAMEWORK,
        version_del_logger=re.compile(
            rf"^FrameworkName: NetScriptFramework\n(?:.{{0,200}}\n){{0,5}}?FrameworkVersion: {_VERSION}", re.MULTILINE
        ),
        version_del_juego=re.compile(
            rf"^GameLibrary: SkyrimSE\n(?:.{{0,200}}\n){{0,5}}?ApplicationVersion: {_VERSION}", re.MULTILINE
        ),
        secciones=MappingProxyType(
            {
                "Possible relevant objects": _Parte.RELEVANTES,
                "Probable callstack": _Parte.LLAMADAS,
                "Registers": _Parte.REGISTROS,
                "Stack": _Parte.PILA,
                "Game plugins": _Parte.PLUGINS,
            }
        ),
        lo_ultimo=_Parte.PLUGINS,
    ),
)

#: Con la primera de cualquiera de los tres termina la cabecera.
_NOMBRES_DE_SECCION: Final = frozenset(nombre for formato in _FORMATOS for nombre in formato.secciones)

_EXCEPCION: Final = re.compile(
    r'^Unhandled (?:native )?exception (?:"([^"\n]{1,80})" )?(?:occurred )?at (?:0x)?([0-9A-Fa-f]{1,16})\b(.*)',
    re.MULTILINE,
)
#: ``SkyrimSE.exe+0734A96``. Se exige la extensión: sin ella, la suma de una instrucción (``rcx+10``) parecería un módulo.
_MODULO: Final = re.compile(
    r'\(?([^\s"(][^"\t]{0,250}?\.[A-Za-z0-9_]{1,8})\+(?:0x)?([0-9A-Fa-f]{1,16})(?:\)|(?=\s)|$)(.*)'
)
#: La fecha va justo antes de la versión del juego o, en .NET Script Framework, unos renglones después. Suelta, puede ser lo que quedó
#: de otro log.
_FECHA_DE_CRASH_LOGGER: Final = re.compile(
    r"CRASH TIME: (\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d):(\d\d)\nSkyrim SSE v", re.ASCII
)
_FECHA_DE_NSF: Final = re.compile(
    r"^GameLibrary: SkyrimSE\n(?:.{0,200}\n){0,8}?Time: (\d{1,2}) ([A-Z][a-z]{2}) (\d{4}) (\d\d):(\d\d):(\d\d)",
    re.MULTILINE | re.ASCII,
)
_MESES: Final = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
#: ``crash-2026-01-10-21-30-05.log``, ``2025-09-09-20-30-27.log`` y ``Crash_2025_7_13_21-35-17.txt``.
_NOMBRE_CON_FECHA: Final = re.compile(
    r"(?:crash[-_])?(\d{4})[-_](\d{1,2})[-_](\d{1,2})[-_](\d{1,2})-(\d{1,2})-(\d{1,2})\.(?:log|txt)",
    re.IGNORECASE | re.ASCII,
)

#: Lo que un log dice una sola vez: qué logger es, qué juego y qué falló. Repetido, hay más de un crash en el archivo, aunque del
#: primero no haya quedado más que un renglón.
_UNA_SOLA_VEZ: Final = (
    ("CrashLoggerSSE v", "trainwreck v", "FrameworkName: "),
    ("Skyrim SSE v", "SkyrimSE v", "GameLibrary: "),
    ("Unhandled exception ", "Unhandled native exception "),
)

_NO_LO_RECONOZCO: Final = (
    "No reconozco el formato. Sé leer los logs de Crash Logger, Trainwreck y .NET Script Framework para Skyrim SE y AE."
)
_NO_DICE_QUE_FALLO: Final = (
    "Lo escribió un logger conocido, pero no dice qué falló: está cortado o no es el log de un crash."
)
_MAS_DE_UN_CRASH: Final = "En este archivo hay más de un crash: no sé qué dato es de cada uno."
_SIN_PLUGINS: Final = (
    "No pude leer entera la lista de plugins, que es lo último que se escribe: "
    "el log está cortado o es de una versión que todavía no conozco."
)
_SIN_DLLS: Final = (
    "No pude leer entera la lista de DLL de SKSE, que es lo último que escribe Trainwreck: "
    "el log está cortado o es de una versión que todavía no conozco."
)
_PLUGINS_DESORDENADOS: Final = (
    "La numeración de la lista de plugins no es la que espero: así no sé de qué mod es cada objeto."
)


def parece_crash_log(lineas: Sequence[str]) -> bool:
    """¿Es un crash de Skyrim SE/AE escrito por un logger conocido? Alcanza con las primeras líneas."""
    cabeza = _leer_cabecera(lineas)
    return _reconocer(cabeza) is not None and _EXCEPCION.search(cabeza) is not None


def fecha_del_nombre(nombre: str) -> datetime | None:
    """La fecha que el logger puso en el nombre del archivo; ``None`` si no es un nombre de crash log."""
    hallado = _NOMBRE_CON_FECHA.fullmatch(nombre)
    return None if hallado is None else _fecha(*map(int, hallado.groups()))


def interpretar_crash(texto: TextoDeLog) -> LecturaDeCrash:
    """Todo lo que se puede afirmar del crash. Con ``motivo``, ``crash`` puede venir igual como evidencia parcial."""
    cabeza = _leer_cabecera(texto.lineas)
    reconocido = _reconocer(cabeza)
    if reconocido is None:
        return LecturaDeCrash(None, MotivoInconcluso.FORMATO_DESCONOCIDO, _NO_LO_RECONOZCO)
    if _hay_mas_de_uno(texto.lineas, cabeza):
        return LecturaDeCrash(None, MotivoInconcluso.FORMATO_DESCONOCIDO, _MAS_DE_UN_CRASH)
    excepcion = _leer_excepcion(cabeza)
    if excepcion is None:
        return LecturaDeCrash(None, MotivoInconcluso.FORMATO_DESCONOCIDO, _NO_DICE_QUE_FALLO)

    formato, version_del_logger, version_del_juego = reconocido
    secciones = _partir_en_secciones(texto.lineas, formato.secciones)
    objetos, faltan_objetos = _leer_objetos(secciones)
    rutas, faltan_rutas = _leer_rutas(secciones)
    scripts, faltan_scripts = _leer_scripts(secciones)
    dlls, faltan_dlls = _leer_dlls(secciones.get(_Parte.DLLS))
    plugins: tuple[PluginDelJuego, ...] | None = None
    motivo: MotivoInconcluso | None = None
    detalle = ""
    sin_anotar: tuple[str, ...] = ()
    if formato.lo_ultimo is _Parte.PLUGINS:
        plugins, motivo, detalle = _leer_plugins(secciones.get(_Parte.PLUGINS))
    elif _estan_todas_las_dlls(secciones, texto.lineas):
        sin_anotar = _despues_de_la_ultima_dll(secciones)
    else:
        motivo, detalle = MotivoInconcluso.TRUNCADO, _SIN_DLLS
    crash = CrashLog(
        nombre_de_archivo=texto.nombre,
        huella=texto.huella,
        modificado_ns=texto.modificado_ns,
        logger=formato.logger,
        version_del_logger=version_del_logger,
        version_del_juego=version_del_juego,
        fecha=_leer_fecha(cabeza) or fecha_del_nombre(texto.nombre),
        excepcion=excepcion,
        pila=_leer_llamadas(_lineas(secciones, _Parte.LLAMADAS)),
        objetos=objetos,
        rutas=rutas,
        scripts=scripts,
        dlls_de_skse=dlls,
        sin_anotar=sin_anotar,
        plugins=plugins,
        sistema=_leer_sistema(_lineas(secciones, _Parte.SISTEMA)),
        recortado=texto.recortado or faltan_objetos or faltan_rutas or faltan_scripts or faltan_dlls,
    )
    return LecturaDeCrash(crash, motivo, detalle)


# --- Cabecera --------------------------------------------------------------------------------------------------------


def _leer_cabecera(lineas: Sequence[str]) -> str:
    """Lo que está antes de la primera sección: qué logger, qué juego y qué falló.

    En las secciones hay textos de la memoria, que pueden decir cualquier cosa: también que son otro crash o de otro logger.
    """
    primeras = lineas[:_LINEAS_DE_CABECERA]
    fin = next((n for n, linea in enumerate(primeras) if _nombre_de_seccion(linea) in _NOMBRES_DE_SECCION), None)
    return "\n".join(primeras[:fin])


def _reconocer(cabeza: str) -> tuple[_Formato, str, str] | None:
    for formato in _FORMATOS:
        del_logger = formato.version_del_logger.search(cabeza)
        del_juego = formato.version_del_juego.search(cabeza)
        if del_logger is not None and del_juego is not None:
            return formato, _version(del_logger[1]), _version(del_juego[1])
    return None


def _version(cruda: str) -> str:
    """``1-15-0-0`` → ``1.15.0`` y ``1.5.97.0`` → ``1.5.97``: la cuarta parte sobra cuando es cero."""
    partes = cruda.replace("-", ".").split(".")
    return ".".join(partes[:3] if len(partes) == 4 and int(partes[3]) == 0 else partes)


def _hay_mas_de_uno(lineas: Sequence[str], cabeza: str) -> bool:
    """¿Quedaron restos de otro crash? Se notan porque se repite algo de lo que un log dice una sola vez.

    Se mira cómo empieza cada renglón, porque un texto de la memoria puede decir cualquier cosa. Esos textos van con sangría: en los
    renglones de la cabecera que no la tienen, cuenta también lo que quedó pegado a uno cortado.
    """
    cabecera = "\n".join(linea for linea in cabeza.split("\n") if not linea[:1].isspace())
    return any(
        sum(linea.startswith(formas) for linea in lineas) > 1 or sum(map(cabecera.count, formas)) > 1
        for formas in _UNA_SOLA_VEZ
    )


def _leer_excepcion(cabeza: str) -> Excepcion | None:
    hallada = _EXCEPCION.search(cabeza)
    if hallada is None:
        return None
    modulo, offset, _ = _separar_modulo(hallada[3])
    return Excepcion(
        linea=cabeza.count("\n", 0, hallada.start()) + 1,
        nombre=hallada[1],
        direccion=int(hallada[2], 16),
        modulo=modulo,
        offset=offset,
    )


def _separar_modulo(texto: str) -> tuple[str | None, int | None, str]:
    """``(módulo, offset, resto)``; sin módulo si la dirección no cae en ninguno."""
    texto = texto.strip()
    hallado = _MODULO.match(texto)
    return (None, None, texto) if hallado is None else (hallado[1], int(hallado[2], 16), hallado[3])


def _leer_fecha(cabeza: str) -> datetime | None:
    if hallada := _FECHA_DE_CRASH_LOGGER.search(cabeza):
        return _fecha(*map(int, hallada.groups()))
    if (hallada := _FECHA_DE_NSF.search(cabeza)) and hallada[2] in _MESES:
        dia, mes, anio, hora, minuto, segundo = hallada.groups()
        return _fecha(int(anio), _MESES.index(mes) + 1, int(dia), int(hora), int(minuto), int(segundo))
    return None


def _fecha(anio: int, mes: int, dia: int, hora: int, minuto: int, segundo: int) -> datetime | None:
    try:
        return datetime(anio, mes, dia, hora, minuto, segundo)
    except ValueError:
        return None


# --- Secciones -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Linea:
    numero: int
    sangria: int
    texto: str


@dataclass(slots=True)
class _Seccion:
    encabezado: str
    lineas: list[_Linea] = field(default_factory=list)


_Secciones = Mapping[_Parte, _Seccion]

_ENCABEZADO: Final = re.compile(r"([A-Za-z][A-Za-z ]{2,40}?) {0,4}(?:[:(]|$)")
_ENCABEZADO_NUEVO: Final = re.compile(r"[A-Z][A-Z0-9 #&()/_+.,'-]{2,80}:$")


def _nombre_de_seccion(linea: str) -> str:
    """El de la sección que abre, o vacío si no abre ninguna. Con sangría no es un encabezado."""
    encabezado = _ENCABEZADO.match(linea.rstrip())
    return "" if encabezado is None else encabezado[1]


def _partir_en_secciones(lineas: Sequence[str], conocidas: Mapping[str, _Parte]) -> _Secciones:
    """Reparte las líneas entre las secciones conocidas y descarta el resto.

    Una sección termina donde empieza otra, aunque no se la conozca: por nombre conocido, por estar toda en mayúsculas con dos puntos
    al final, o porque el texto vuelve al margen en una sección que venía con sangría.
    """
    secciones: dict[_Parte, _Seccion] = {}
    actual: _Seccion | None = None
    for numero, cruda in enumerate(lineas, start=1):
        texto = cruda.strip()
        if cruda.startswith("}"):  # La llave con que .NET Script Framework cierra cada sección.
            actual = None
        if texto in ("", "{", "}"):
            continue
        sangria = len(cruda) - len(cruda.lstrip())
        if sangria == 0:
            parte = conocidas.get(_nombre_de_seccion(cruda))
            if parte is not None:
                actual = secciones.setdefault(parte, _Seccion(texto))
                continue
            if _ENCABEZADO_NUEVO.match(texto) or (actual is not None and actual.lineas and actual.lineas[0].sangria):
                actual = None
        if actual is not None:
            actual.lineas.append(_Linea(numero, sangria, texto))
    return secciones


def _lineas(secciones: _Secciones, parte: _Parte) -> Sequence[_Linea]:
    return secciones[parte].lineas if parte in secciones else ()


# --- Pila de llamadas, DLL y sistema ---------------------------------------------------------------------------------

_MARCO: Final = re.compile(r"\[ {0,8}\d{1,5} {0,8}\]\s{0,8}(?:\[[A-Z]{1,4}\]\s{0,8})?0x[0-9A-Fa-f]{1,16}\b(.*)")
#: El nombre, la versión y lo que haya después. ``v`` y ``v1.`` no son versiones: están cortadas.
_DLL: Final = re.compile(r"(.{1,250}\.dll)(?:\s{1,250}v([0-9](?:[\w.-]{0,40}\w)?))?(\s.*)?", re.IGNORECASE)
#: Lo que carga a los demás no es uno de ellos: Trainwreck lista ``skse64_1_6_1170.dll`` junto con sus plugins.
_SKSE: Final = re.compile(r"skse64_[\d_]{1,40}\.dll", re.IGNORECASE | re.ASCII)
_LA_DE_TRAINWRECK: Final = "trainwreck.dll"
_ENCABEZADO_DE_DLLS: Final = "SCRIPT EXTENDER PLUGINS:"
_RAM: Final = re.compile(
    r"(?:PHYSICAL MEMORY|RAM):\s{0,8}(\d{1,6}(?:\.\d{1,4})?)\s?(?:Gi?B)?\s?/\s?(\d{1,6}(?:\.\d{1,4})?)\s?Gi?B", re.ASCII
)
_GPU: Final = "GPU #1:"


def _leer_llamadas(lineas: Iterable[_Linea]) -> tuple[Marco, ...]:
    marcos: list[Marco] = []
    for linea in lineas:
        if hallado := _MARCO.match(linea.texto):
            modulo, offset, resto = _separar_modulo(hallado[1])
            marcos.append(Marco(linea.numero, modulo, offset, " ".join(resto.split())[:_LARGO_DE_DETALLE]))
            if len(marcos) == TOPE_DE_MARCOS:
                break
    return tuple(marcos)


def _leer_dlls(seccion: _Seccion | None) -> tuple[tuple[DllDeSkse, ...] | None, bool]:
    """Las DLL que lista el log (``None`` si no las lista), y si quedó algo sin entender: un renglón, o lo que sigue al nombre."""
    if seccion is None:
        return None, False
    halladas = [_DLL.fullmatch(linea.texto) for linea in seccion.lineas]
    dlls = tuple(
        DllDeSkse(hallada[1], hallada[2]) for hallada in halladas if hallada and not _SKSE.fullmatch(hallada[1])
    )
    return dlls, any(hallada is None or (hallada[2] is None and hallada[3]) for hallada in halladas)


def _estan_todas_las_dlls(secciones: _Secciones, lineas: Sequence[str]) -> bool:
    """¿Está entera la lista de DLL de Trainwreck? No dice cuántas son, así que se la compara con lo demás que dice el log.

    Cada renglón tiene que decir lo mismo que ``MODULES``, y después no puede haber nada: así ninguno quedó por la mitad. Tiene que
    figurar la del propio logger, que seguro estaba cargada. Y las versiones van en una columna que deja lugar justo para el nombre más
    largo: si sobra, ese nombre falta. Lo que esto no ve lo dice ``CrashLog.sin_anotar``.
    """
    seccion = secciones.get(_Parte.DLLS)
    if seccion is None or seccion.encabezado != _ENCABEZADO_DE_DLLS or not seccion.lineas:
        return False
    halladas = [hallada for linea in seccion.lineas if (hallada := _DLL.fullmatch(linea.texto)) and not hallada[3]]
    if len(halladas) < len(seccion.lineas) or any(lineas[seccion.lineas[-1].numero :]):
        return False
    dlls = {(hallada[1], hallada[2]) for hallada in halladas}
    columna = max(hallada.end(1) for hallada in halladas) + len(" v")
    en_columna = {hallada.start(2) for hallada in halladas if hallada[2]} <= {columna}
    # Fuera del ASCII no se sabe cuántas letras contó el logger.
    en_columna |= not all(nombre.isascii() for nombre, _ in dlls)
    return en_columna and dlls <= set(_leer_modulos(secciones)) and _LA_DE_TRAINWRECK in dict(dlls)


def _despues_de_la_ultima_dll(secciones: _Secciones) -> tuple[str, ...]:
    """La lista va en orden alfabético y solo con lo que termina en ``.dll``, en minúsculas: ``DynDOLOD.DLL`` nunca figura."""
    ultima = secciones[_Parte.DLLS].lineas[-1].texto.lower()
    return tuple(
        nombre for nombre, _ in _leer_modulos(secciones) if nombre.endswith(".dll") and nombre.lower() > ultima
    )


def _leer_modulos(secciones: _Secciones) -> list[tuple[str, str | None]]:
    """``(nombre, versión)`` de todo lo que estaba cargado. Lo que lleva dos puntos no es un archivo: es un dato del de arriba."""
    modulos: list[tuple[str, str | None]] = []
    for linea in _lineas(secciones, _Parte.MODULOS):
        clave, dos_puntos, valor = linea.texto.partition(":")
        if not dos_puntos:
            modulos.append((linea.texto, None))
        elif clave == "Version" and modulos:
            modulos[-1] = (modulos[-1][0], valor.strip().removeprefix("v") or None)
    return modulos


def _leer_sistema(lineas: Iterable[_Linea]) -> Sistema:
    usada = total = gpu = None
    for linea in lineas:
        if ram := _RAM.match(linea.texto):
            usada, total = float(ram[1]), float(ram[2])
        elif linea.texto.startswith(_GPU):
            gpu = linea.texto.removeprefix(_GPU).strip()[:_LARGO_DE_NOMBRE]
    return Sistema(ram_usada_gb=usada, ram_total_gb=total, gpu=gpu)


# --- Objetos del juego -----------------------------------------------------------------------------------------------

_ORIGENES: Final = (
    (_Parte.RELEVANTES, OrigenDeObjeto.RELEVANTE),
    (_Parte.REGISTROS, OrigenDeObjeto.REGISTRO),
    (_Parte.PILA, OrigenDeObjeto.PILA),
)
#: Dónde estaba el valor (``[RSP+1F8 ] 0x…``, ``RAX 0x…``, ``RSP+428:``, ``AX: 0x…`` o ``[  12]``) y, después, qué era.
_ENTRADA: Final = re.compile(
    r"(?:\[ {0,8}(?:R?SP\+[0-9A-Fa-f]{1,8}|\d{1,8}) {0,16}\]"
    r"|R?SP\+[0-9A-Fa-f]{1,8}:"
    r"|(?:R?(?:[ABCD]X|[SD]I|[BSI]P)|R\d{1,2}):?)"
    r"\s{1,80}(?:0x[0-9A-Fa-f]{1,16}\s{1,80})?(\S.*)"
)
#: ``(TESObjectREFR*) [0x00107D6F] (Parche.esp)``; las propiedades, si hay, vienen en las líneas de abajo.
_PUNTERO: Final = re.compile(r"\(([^()]{1,200}?)\*{1,2}\)(?:\s{0,8}\[0x([0-9A-Fa-f]{1,8})\])?(.*)")
_NO_SON_OBJETOS: Final = frozenset({"void", "char", "wchar_t"})
#: .NET Script Framework pone todo en la misma línea: ``PlayerCharacter(FormId: 00000014, BaseForm: TESNPC(File: `Parche.esp`))``.
_OBJETO_DE_NSF: Final = re.compile(r"[A-Za-z_][\w:<>~]{1,100}\(", re.ASCII)
#: Un dato (``clave``, y texto o número), un paréntesis que se abre, con su ``tipo`` si es un objeto, uno que se cierra, o un texto sin
#: clave. Si el texto no se cierra, llega hasta el final del renglón: adentro no se busca nada, porque lo que dice lo eligió un mod.
_PIEZA_DE_NSF: Final = re.compile(
    r"(\w{1,40}): (?:`([^`]{1,4000})`|([0-9A-Fa-f]{1,8})\b)|([A-Za-z_][\w:<>~]{1,100}|)\(|\)|`(?:[^`]{0,4000}`|.*)",
    re.ASCII,
)
_FORM_ID: Final = re.compile(r"(?:0x)?([0-9A-Fa-f]{1,8})")

_NOMBRE, _ID, _TIPO, _ARCHIVO, _CADENA = "nombre", "form_id", "tipo_de_form", "archivo", "cadena"
_PROPIEDADES: Final = MappingProxyType(
    {
        "Name": _NOMBRE,
        "GetFullName": _NOMBRE,
        "FormID": _ID,
        "FormType": _TIPO,
        "File": _ARCHIVO,
        "Modified by": _CADENA,
    }
)
_PROPIEDADES_DE_NSF: Final = MappingProxyType({"Name": _NOMBRE, "FormId": _ID, "File": _CADENA})
#: De lo que cuelga de otro objeto, a veces el log no dice la clase. Si tiene FormID, es un ``TESForm``.
_CLASE_SIN_NOMBRAR: Final = "TESForm"
#: Así empiezan las clases de una malla, que nunca tienen FormID propio: las del motor gráfico y las de la física.
_CLASES_DE_MALLA: Final = ("Ni", "BS", "bhk", "hk")


@dataclass(slots=True)
class _Descripcion:
    """Lo que el log dice de **un** objeto, mientras se lo lee."""

    linea: int
    origen: OrigenDeObjeto
    tipo: str
    sangria: int
    propiedades: dict[str, str] = field(default_factory=dict)
    #: Si la malla de arriba puede tomar estos datos. La base de un personaje no es su dueño.
    puede_ser_duenio: bool = True

    @property
    def form_id(self) -> int | None:
        hallado = _FORM_ID.fullmatch(self.propiedades.get(_ID, ""))
        # 00000000 es «sin FormID», no el primer objeto de Skyrim.esm.
        return int(hallado[1], 16) or None if hallado else None

    @property
    def plugins(self) -> tuple[str, ...]:
        valores = self.propiedades
        archivos = valores[_CADENA].split("->") if _CADENA in valores else [valores.get(_ARCHIVO, "")]
        return tuple(archivo.strip() for archivo in archivos if _es_plugin(archivo.strip()))

    @property
    def se_identifica(self) -> bool:
        return not self.propiedades.keys() <= {_NOMBRE}

    @property
    def es_malla(self) -> bool:
        return self.tipo.startswith(_CLASES_DE_MALLA)

    @property
    def clave(self) -> tuple[object, ...]:
        """Dos descripciones con la misma clave son del mismo objeto.

        Un FormID es de un solo objeto, lo llame como lo llame cada parte del log. Una malla lleva el de su dueño, así que dos del mismo
        personaje se distinguen por el nombre. Sin FormID, es el mismo solo si el log dice lo mismo de los dos, sin acortar nada.
        """
        nombre = self.propiedades.get(_NOMBRE)
        if self.form_id is None:
            return self.tipo, nombre, self.propiedades.get(_TIPO), self.plugins
        return (self.tipo, self.form_id, nombre) if self.es_malla else (self.form_id,)

    def anotar(self, propiedad: str, valor: str) -> None:
        if valor := valor.strip().strip('"'):
            self.propiedades.setdefault(propiedad, valor)

    def como_objeto(self) -> ObjetoDelJuego:
        valores = self.propiedades
        return ObjetoDelJuego(
            linea=self.linea,
            origen=self.origen,
            tipo=self.tipo,
            nombre=valores.get(_NOMBRE, "")[:_LARGO_DE_NOMBRE] or None,
            form_id=self.form_id,
            tipo_de_form=valores.get(_TIPO, "").partition(" (")[0][:_LARGO_DE_NOMBRE] or None,
            plugins=self.plugins,
            repeticiones=1,
        )


@dataclass(slots=True)
class _Entrada:
    """Un valor de un registro o de la pila: el objeto al que apunta, si es uno, y las líneas que lo describen."""

    margen: int
    objetos: list[_Descripcion]
    #: Quedó algo afuera: un renglón roto, o datos que no se sabe de qué objeto eran.
    falta_algo: bool = False
    lineas: list[_Linea] = field(default_factory=list)
    cerrada: bool = False

    def agregar(self, linea: _Linea) -> None:
        """La que vuelve al margen cierra la entrada: de ahí en más no se sabe de quién es cada dato, y no se le adjudica a ninguno."""
        self.cerrada |= linea.sangria <= self.margen
        if self.cerrada or not self.objetos:
            self.falta_algo |= linea.texto.partition(":")[0] in _PROPIEDADES
        else:
            self.lineas.append(linea)

    def _repartir(self) -> None:
        """Le da cada línea al objeto abierto a esa altura.

        El de la entrada está en la menor sangría, aunque el log empiece por algo de más adentro: lo que tiene más cuelga de él.
        """
        propio = self.objetos[0]
        propio.sangria = min((linea.sangria for linea in self.lineas), default=self.margen)
        abiertos = [propio]
        for linea in self.lineas:
            while linea.sangria < abiertos[-1].sangria:
                abiertos.pop()
            if linea.sangria > abiertos[-1].sangria:
                abiertos.append(_Descripcion(linea.numero, propio.origen, _CLASE_SIN_NOMBRAR, linea.sangria))
                self.objetos.append(abiertos[-1])
            clave, _, valor = linea.texto.partition(":")
            if clave in _PROPIEDADES:
                abiertos[-1].anotar(_PROPIEDADES[clave], valor)

    def sin_mezclar(self) -> list[_Descripcion]:
        """El objeto y, aparte, los que cuelgan de él: ninguno se queda con el FormID ni con los plugins de otro.

        La excepción es una malla: no tiene FormID, así que toma los datos del objeto más cercano, que es su dueño. Un personaje sí lo
        tiene: si el log no lo dice, se queda sin él. Cualquiera se completa con un bloque de abajo que repita su mismo FormID.
        """
        if not self.objetos:
            return []
        self._repartir()
        propio, *de_abajo = self.objetos
        aparte = []
        for otro in sorted((d for d in de_abajo if d.se_identifica), key=lambda d: d.sangria):
            toma_de_su_duenio = propio.es_malla and not propio.se_identifica and otro.puede_ser_duenio
            if toma_de_su_duenio or (propio.form_id is not None and otro.form_id == propio.form_id):
                propio.propiedades = otro.propiedades | propio.propiedades
            else:
                aparte.append(otro)
        return [propio, *aparte]


def _es_plugin(nombre: str) -> bool:
    return nombre.lower().endswith((".esp", ".esm", ".esl"))


def _leer_objetos(secciones: _Secciones) -> tuple[tuple[ObjetoDelJuego, ...], bool]:
    """Los objetos sin repetir, en orden de aparición, y si algo quedó afuera: por el tope o por no saber de quién era."""
    vistos: dict[tuple[object, ...], ObjetoDelJuego] = {}
    faltan = False
    for entrada in _entradas(secciones):
        faltan |= entrada.falta_algo
        for descripcion in entrada.sin_mezclar():
            nuevo, clave = descripcion.como_objeto(), descripcion.clave
            if previo := vistos.get(clave):
                vistos[clave] = replace(
                    previo,
                    tipo=nuevo.tipo if previo.tipo == _CLASE_SIN_NOMBRAR else previo.tipo,
                    nombre=previo.nombre or nuevo.nombre,
                    tipo_de_form=previo.tipo_de_form or nuevo.tipo_de_form,
                    # La cadena más larga: una aparición puede nombrar solo al que creó el objeto y otra, al que gana.
                    plugins=max(previo.plugins, nuevo.plugins, key=len),
                    repeticiones=previo.repeticiones + 1,
                )
            elif len(vistos) < TOPE_DE_OBJETOS:
                vistos[clave] = nuevo
            else:
                faltan = True
    return tuple(vistos.values()), faltan


def _entradas(secciones: _Secciones) -> Iterator[_Entrada]:
    for parte, origen in _ORIGENES:
        entrada: _Entrada | None = None
        for linea in _lineas(secciones, parte):
            if hallada := _ENTRADA.match(linea.texto):
                if entrada is not None:
                    yield entrada
                entrada = _abrir_entrada(linea, origen, hallada[1])
            elif entrada is not None:
                entrada.agregar(linea)
        if entrada is not None:
            yield entrada


def _abrir_entrada(linea: _Linea, origen: OrigenDeObjeto, descripcion: str) -> _Entrada:
    """La entrada que empieza en esta línea; sin objetos si el valor es un número, un texto o código."""
    puntero = _PUNTERO.match(descripcion)
    if puntero and (tipo := puntero[1].strip()) not in _NO_SON_OBJETOS:
        objeto = _Descripcion(linea.numero, origen, tipo, linea.sangria)
        objeto.anotar(_ID, puntero[2] or "")
        # Solo si es un plugin: cualquier otro texto taparía el ``File:`` que puede venir abajo.
        if _es_plugin(archivo := puntero[3].strip().removeprefix("(").removesuffix(")")):
            objeto.anotar(_ARCHIVO, archivo)
        return _Entrada(linea.sangria, [objeto])
    if _OBJETO_DE_NSF.match(descripcion):
        return _Entrada(linea.sangria, *_objetos_de_nsf(linea, origen, descripcion))
    return _Entrada(linea.sangria, [])


def _objetos_de_nsf(linea: _Linea, origen: OrigenDeObjeto, descripcion: str) -> tuple[list[_Descripcion], bool]:
    """El objeto de la línea y los que trae adentro, cada uno con sus datos, y si la línea está rota y puede faltar algo."""
    objetos: list[_Descripcion] = []
    abiertos: list[_Descripcion] = []
    for pieza in _PIEZA_DE_NSF.finditer(descripcion):
        clave, texto, numero, tipo = pieza.groups()
        if tipo is not None:
            tipo = tipo or _CLASE_SIN_NOMBRAR
            objeto = _Descripcion(linea.numero, origen, tipo, linea.sangria + len(abiertos))
            # Hasta la malla de arriba de todo no puede haber en el medio nada que no sea una malla.
            objeto.puede_ser_duenio = not abiertos or (abiertos[-1].es_malla and abiertos[-1].puede_ser_duenio)
            abiertos.append(objeto)
            objetos.append(objeto)
        elif pieza[0] == ")":
            abiertos.pop()
            if not abiertos:
                break
        elif clave in _PROPIEDADES_DE_NSF:
            # ``gana <- lo crea``: se da vuelta para que el orden sea el mismo que en Crash Logger.
            valor = "->".join(reversed(texto.split("<-"))) if clave == "File" and texto else texto or numero
            abiertos[-1].anotar(_PROPIEDADES_DE_NSF[clave], valor)
    return objetos, bool(abiertos)


# --- Rutas de archivos -----------------------------------------------------------------------------------------------

_FUERA_DE_UNA_RUTA: Final = re.compile(r'["`<>|*?\t]')
_EXTENSION: Final = r"\.(?:nif|dds|hkx|tri)(?!\w)"
#: Donde termina el archivo. Si sigue una barra es una carpeta, y si sigue otra extensión, el nombre no terminó: ``casco.nif.nif``.
_EXTENSION_DE_ASSET: Final = re.compile(rf"[^\\/.\s]{_EXTENSION}(?![\\/]|{_EXTENSION})", re.IGNORECASE)
_SEPARADORES: Final = re.compile(r"[\\/]+")
_RAICES: Final = frozenset({"meshes", "textures"})


def _leer_rutas(secciones: _Secciones) -> tuple[tuple[RutaDeArchivo, ...], bool]:
    """Los archivos nombrados sin repetir, en orden de aparición, y si alguno quedó afuera por el tope."""
    vistas: dict[str, RutaDeArchivo] = {}
    faltan = False
    for parte, _ in _ORIGENES:
        for linea in _lineas(secciones, parte):
            for trozo in _FUERA_DE_UNA_RUTA.split(linea.texto):
                if (hallada := _EXTENSION_DE_ASSET.search(trozo)) is None:
                    continue
                ruta, exacta = _normalizar_ruta(trozo[: hallada.end()])
                if previa := vistas.get(ruta):
                    vistas[ruta] = replace(previa, repeticiones=previa.repeticiones + 1)
                elif len(vistas) < TOPE_DE_RUTAS:
                    vistas[ruta] = RutaDeArchivo(linea.numero, ruta, exacta, repeticiones=1)
                else:
                    faltan = True
    return tuple(vistas.values()), faltan


def _normalizar_ruta(cruda: str) -> tuple[str, bool]:
    """``(ruta, exacta)``: relativa a ``Data``. Si sube con ``..`` o está en otra carpeta del disco, queda solo el nombre.

    La memoria puede traer el principio cortado: ``ta\\MESHES\\x.nif`` todavía identifica el archivo, ``HES\\x.nif`` ya no.
    """
    partes = [parte for parte in _SEPARADORES.split(cruda.lower()) if parte not in ("", ".")]
    # La unidad de disco solo puede ir al principio: ``textures\\C:\\…`` (una malla mal exportada) no es un archivo de ``Data``.
    if ".." not in partes and not any(":" in parte for parte in partes[1:]):
        for i, parte in enumerate(partes):
            if parte in _RAICES and (i == 0 or partes[i - 1] == "data" or (i == 1 and "data".endswith(partes[0]))):
                return "/".join(partes[i:]), True
        if ":" not in cruda:
            return "/".join(partes), False
    return partes[-1].rpartition(":")[2], False


# --- Scripts ---------------------------------------------------------------------------------------------------------

#: Con lo que Skyrim lee un script del disco y lo une a los que usa. Si están, el crash fue mientras hacía eso.
_CARGADOR: Final = re.compile(r"\(?BSScript::(?:CompiledScriptLoader|LinkerProcessor)\b")
_TEXTO: Final = re.compile(r'\(char\*\)\s{1,8}"([^"]{1,4000})"')
_SCRIPT: Final = re.compile(r"([A-Za-z_]\w{0,199})(\.(?:psc|pex))?", re.IGNORECASE | re.ASCII)


def _leer_scripts(secciones: _Secciones) -> tuple[tuple[ScriptNombrado, ...] | None, bool]:
    """Los scripts nombrados sin repetir, en orden de aparición, y si alguno quedó afuera por el tope. ``None`` si no cargaba ninguno.

    De la carpeta en que se compiló no queda nada, que lleva el usuario de Windows de quien lo hizo.
    """
    vistos: dict[str, ScriptNombrado] = {}
    cargaba = faltan = False
    for parte, _ in _ORIGENES:
        for linea in _lineas(secciones, parte):
            if (entrada := _ENTRADA.match(linea.texto)) is None:
                continue
            cargaba |= _CARGADOR.match(entrada[1]) is not None
            if (texto := _TEXTO.fullmatch(entrada[1])) is None:
                continue
            *carpetas, archivo = _SEPARADORES.split(texto[1])
            hallado = _SCRIPT.fullmatch(archivo)
            if hallado is None or (carpetas and not hallado[2]):
                continue
            clave, es_seguro = hallado[1].lower(), hallado[2] is not None
            if previo := vistos.get(clave):
                vistos[clave] = replace(previo, es_seguro=previo.es_seguro or es_seguro)
            elif len(vistos) < TOPE_DE_SCRIPTS:
                vistos[clave] = ScriptNombrado(linea.numero, hallado[1], es_seguro)
            else:
                faltan = True
    return (tuple(vistos.values()), faltan) if cargaba else (None, False)


# --- Plugins ---------------------------------------------------------------------------------------------------------

_PLUGIN: Final = re.compile(r"\[ {0,8}(?:FE[ :]{0,8}([0-9A-Fa-f]{1,3})|([0-9A-Fa-f]{1,3})) {0,8}\]\s{0,80}(\S.*)")
_TOTAL: Final = re.compile(
    r"Light:\s{0,8}\d{1,5}\s{1,80}Regular:\s{0,8}\d{1,5}\s{1,80}Total:\s{0,8}(\d{1,5})", re.ASCII
)
#: ``PLUGINS:`` o ``Game plugins (903)``. Con cualquier otra cosa, está roto.
_ENCABEZADO_DE_PLUGINS: Final = re.compile(r"[A-Za-z ]{1,40}(?:\((\d{1,5})\))?:?", re.ASCII)


def _leer_plugins(
    seccion: _Seccion | None,
) -> tuple[tuple[PluginDelJuego, ...], MotivoInconcluso | None, str]:
    """``(plugins, motivo, detalle)``: con ``motivo``, la lista no sirve para saber de qué mod es un FormID.

    Hay que entender cada renglón entero. También el encabezado y el del total: sin ellos parece una versión que no declara cuántos son.
    """
    if seccion is None:
        return (), MotivoInconcluso.TRUNCADO, _SIN_PLUGINS
    encabezado = _ENCABEZADO_DE_PLUGINS.fullmatch(seccion.encabezado)
    declarados = int(encabezado[1]) if encabezado and encabezado[1] else None
    plugins: list[PluginDelJuego] = []
    comunes: list[str] = []
    light: list[str] = []
    todas_enteras = encabezado is not None
    for linea in seccion.lineas:
        if total := _TOTAL.fullmatch(linea.texto):
            declarados = int(total[1])
            continue
        hallado = _PLUGIN.match(linea.texto)
        # El nombre es todo lo que queda de la línea: ``Parche.esp - Otro.e`` está cortado, no es ``Parche.esp``.
        if hallado is None or not _es_plugin(hallado[3]):
            todas_enteras = False
            continue
        es_light = hallado[1] is not None
        indices = light if es_light else comunes
        plugins.append(PluginDelJuego(hallado[3], len(indices), es_light))
        indices.append(hallado[1] or hallado[2])

    # Sin un total, tiene que estar por lo menos ``Skyrim.esm``.
    completa = todas_enteras and (bool(comunes) if declarados is None else declarados == len(plugins))
    if not completa:
        detalle = (
            _SIN_PLUGINS
            if declarados in (None, len(plugins))
            else f"El log declara {declarados} plugins y pude leer {len(plugins)}: así no sé de qué mod es cada objeto."
        )
        return tuple(plugins), MotivoInconcluso.TRUNCADO, detalle
    if not (_es_correlativa(comunes) and _es_correlativa(light)):
        return tuple(plugins), MotivoInconcluso.FORMATO_DESCONOCIDO, _PLUGINS_DESORDENADOS
    return tuple(plugins), None, ""


def _es_correlativa(indices: Sequence[str]) -> bool:
    """¿Van de a uno desde cero? En hexadecimal, como un FormID, o en decimal, pero todos igual.

    Si cada renglón pudiera elegir, después de ``[F]`` valdría ``[16]``, y no se notaría que en el medio faltan seis.
    """
    sin_ceros = [indice.upper().lstrip("0") or "0" for indice in indices]
    return any(sin_ceros == [format(n, base) for n in range(len(indices))] for base in ("X", "d"))
