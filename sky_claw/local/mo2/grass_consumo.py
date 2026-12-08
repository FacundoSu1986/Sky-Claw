"""Política de consumo de la caché de pasto: Grass Cache Helper NG no se habilita sin caché.

**Por qué existe.** Grass Cache Helper NG (Nexus 101095) con ``SetGrassLoadCreate=1`` —el
valor de su INI de fábrica— fuerza ``bAllowCreateGrass=false`` y redirige la carga del pasto
a archivos ``.cgid``. Sin una caché generada para ese load order, Skyrim queda **sin pasto y
sin ningún error** (verificado en el C++ de GCH 1.0.3). Instalarlo es inocuo; *habilitarlo*
antes de tener caché rompe el juego en silencio.

**La propiedad.** Ninguna escritura de ``modlist.txt`` hecha por Sky-Claw puede pasar un mod
que contiene ``SKSE/Plugins/GrassCacheHelperNG.dll`` de «no habilitado» a «habilitado». La
política mira la TRANSICIÓN (estado anterior → estado resultante), no el estado: deshabilitar,
quitar o reescribir un perfil que ya tenía GCH habilitado siempre se permite, así el operador
nunca queda trabado y el guard no apaga nada por su cuenta. Además, *registrar* un mod
(``add_mod_to_modlist``, ``toggle_mod_in_modlist`` con ``enable=True``) se inspecciona aunque su
entrada ya estuviera habilitada (:func:`exigir_registro_permitido`, review #1109): el nombre pudo
habilitarse sin carpeta y recibir GCH después. Mover un GCH ya habilitado con
``highest_priority`` también es registrar: se rechaza sin tocar el archivo (se reordena desde MO2).

**Dónde se aplica.** En el embudo ``MO2Controller._escribir_modlist`` (``vfs.py``), la única
salida a disco del archivo: así cubre a todas las superficies (agente LLM, GUI, clon de
grass) sin que cada una tenga que acordarse. Lo anclan los censos por AST de
``tests/test_grass_consumo_embudo.py``.

**Identidad por contenido.** GCH se reconoce por su DLL, sin distinguir mayúsculas (MO2 monta
``mods/<Nombre>`` sobre NTFS), y no por el nombre de la carpeta: un GCH instalado a mano con
otro nombre es el mismo riesgo. «No lo pude inspeccionar» se trata como GCH (fail-closed).

Cuando exista una caché certificada (PR-L), esta regla fija se reemplaza por una política por
estado (``GCH habilitado ⇒ caché certificada, fresca y ganadora``). Este módulo no importa
``vfs`` para que el embudo pueda importarlo sin ciclos.
"""

from __future__ import annotations

import os
import pathlib
from collections.abc import Iterable

__all__ = [
    "GCH_DLL_REL",
    "GrassCacheHelperSinCacheError",
    "contiene_grass_cache_helper",
    "exigir_registro_permitido",
    "exigir_transicion_permitida",
    "mods_habilitados",
    "mods_habilitados_con_gch",
    "resolver_carpeta_de_mod",
]

#: Ruta relativa de la DLL de Grass Cache Helper NG dentro de la carpeta de un mod de MO2.
GCH_DLL_REL: tuple[str, ...] = ("SKSE", "Plugins", "GrassCacheHelperNG.dll")


class GrassCacheHelperSinCacheError(RuntimeError):
    """Una escritura del ``modlist.txt`` habilitaría Grass Cache Helper NG sin caché de pasto.

    ``ya_habilitado`` es ``True`` cuando la entrada del mod YA estaba habilitada en el perfil
    (el rechazo no cambió nada, pero GCH sigue activo): quien instaló archivos en esa carpeta
    tiene que reaccionar, porque su instalación fue lo que activó GCH (review #1109).
    """

    def __init__(self, mensaje: str, *, nombre: str = "", ya_habilitado: bool = False, es_gch: bool = False) -> None:
        super().__init__(mensaje)
        self.nombre = nombre
        self.ya_habilitado = ya_habilitado
        #: ``True`` solo si se CONFIRMÓ que la carpeta trae GCH (no si no se pudo inspeccionar).
        self.es_gch = es_gch


def mods_habilitados(lineas: Iterable[str]) -> dict[str, str]:
    """Mods habilitados (``+Nombre``) de las líneas de un ``modlist.txt``: clave → grafía escrita.

    La clave es ``nombre.lower()``, la misma identidad de ``vfs._clave_de_nombre_de_mod``
    (MO2 resuelve ``mods/<Nombre>`` sobre un sistema de archivos que no distingue
    mayúsculas). Comentarios, líneas en blanco, ``-Nombre`` y ``*DLC`` no cuentan.
    """
    habilitados: dict[str, str] = {}
    for cruda in lineas:
        linea = cruda.strip()
        if not linea.startswith("+"):
            continue
        nombre = linea[1:].strip()
        if nombre:
            habilitados.setdefault(nombre.lower(), nombre)
    return habilitados


def _hijo_sin_mayusculas(carpeta: pathlib.Path, nombre: str, *, directorio: bool) -> pathlib.Path | None:
    """La entrada ``nombre`` de ``carpeta`` sin distinguir mayúsculas, o ``None`` si no está.

    Una carpeta que no existe (o que no es carpeta) no tiene hijos: ``None``. Cualquier otro
    ``OSError`` (permisos, I/O) se propaga: el caller lo trata como «no inspeccionable».
    """
    buscado = nombre.lower()
    try:
        with os.scandir(carpeta) as entradas:
            for entrada in entradas:
                if entrada.name.lower() != buscado:
                    continue
                if entrada.is_dir() if directorio else entrada.is_file():
                    return pathlib.Path(entrada.path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return None


def contiene_grass_cache_helper(carpeta: pathlib.Path) -> bool:
    """``True`` si ``carpeta`` (un mod de MO2) trae ``SKSE/Plugins/GrassCacheHelperNG.dll``.

    Compara cada tramo sin distinguir mayúsculas. Si la carpeta no existe devuelve ``False``
    (no hay nada que USVFS monte); un error de lectura se propaga como ``OSError``.
    """
    actual: pathlib.Path | None = carpeta
    for tramo in GCH_DLL_REL[:-1]:
        actual = _hijo_sin_mayusculas(actual, tramo, directorio=True) if actual is not None else None
    if actual is None:
        return False
    return _hijo_sin_mayusculas(actual, GCH_DLL_REL[-1], directorio=False) is not None


def resolver_carpeta_de_mod(mods_dir: pathlib.Path, nombre: str) -> pathlib.Path | None:
    """La carpeta ``mods/<nombre>`` que MO2 montaría, sin distinguir mayúsculas.

    Un nombre que no es un único componente de ruta no resuelve a ninguna carpeta de
    ``mods/`` (MO2 no lo montaría): ``None``. Un ``OSError`` distinto de «no existe» se
    propaga.
    """
    if nombre in {"", ".", ".."} or pathlib.PurePath(nombre).name != nombre or "/" in nombre or "\\" in nombre:
        return None
    exacta = mods_dir / nombre
    if exacta.is_dir():
        return exacta
    return _hijo_sin_mayusculas(mods_dir, nombre, directorio=True)


def mods_habilitados_con_gch(lineas: Iterable[str], mods_dir: pathlib.Path) -> tuple[str, ...]:
    """Los mods habilitados en ``lineas`` cuya carpeta trae Grass Cache Helper NG.

    Solo lectura. Un ``OSError`` al inspeccionar se propaga: quien lo llama decide si eso
    bloquea (el embudo) o se informa (la advertencia de ``setup_tools``).
    """
    con_gch: list[str] = []
    for nombre in mods_habilitados(lineas).values():
        carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
        if carpeta is not None and contiene_grass_cache_helper(carpeta):
            con_gch.append(nombre)
    return tuple(con_gch)


def exigir_transicion_permitida(
    *,
    antes: Iterable[str],
    despues: Iterable[str],
    mods_dir: pathlib.Path,
    perfil: str,
) -> None:
    """Rechaza la escritura si habilita un mod con Grass Cache Helper NG (o uno no inspeccionable).

    Solo se evalúan los mods que pasan de no habilitados (ausentes o ``-``) a habilitados.

    Raises:
        GrassCacheHelperSinCacheError: con el nombre del mod y el motivo en español.
    """
    antes = list(antes)  # se recorre dos veces (estado anterior y mensaje de cada rechazo)
    habilitados_antes = mods_habilitados(antes)
    nuevos = [nombre for clave, nombre in mods_habilitados(despues).items() if clave not in habilitados_antes]
    for nombre in nuevos:
        # `nuevos` no estaban habilitados en `antes`: el mensaje dirá «queda inactivo».
        exigir_registro_permitido(nombre=nombre, mods_dir=mods_dir, perfil=perfil, lineas_actuales=antes)


def exigir_registro_permitido(
    *,
    nombre: str,
    mods_dir: pathlib.Path,
    perfil: str,
    lineas_actuales: Iterable[str],
) -> None:
    """Rechaza REGISTRAR ``nombre`` como habilitado si su carpeta trae GCH (o no se puede mirar).

    Complementa a :func:`exigir_transicion_permitida`: que la entrada del perfil ya estuviera
    habilitada no prueba nada sobre su contenido. Un nombre pudo habilitarse cuando no tenía
    carpeta y un instalador llenarla con GCH después; volver a registrarlo no es una transición,
    pero sí una habilitación (review #1109). Lo llaman los registradores de ``MO2Controller``
    (``add_mod_to_modlist`` y ``toggle_mod_in_modlist`` con ``enable=True``) antes de decidir si
    escriben; deshabilitar, quitar y la reescritura brokered no registran nada.

    ``lineas_actuales`` (el ``modlist.txt`` leído bajo el lock) solo cambia el MENSAJE: si la
    entrada ya estaba habilitada, el rechazo no cambia el perfil y GCH sigue activo, y eso se
    dice en vez de «queda inactivo» (el guard nunca desactiva nada por su cuenta).

    Raises:
        GrassCacheHelperSinCacheError: con el nombre del mod y el motivo en español.
    """
    ya_habilitado = nombre.lower() in mods_habilitados(lineas_actuales)
    try:
        carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
        es_gch = carpeta is not None and contiene_grass_cache_helper(carpeta)
    except OSError as exc:
        raise GrassCacheHelperSinCacheError(
            f"No habilité '{nombre}' en el perfil '{perfil}': no pude inspeccionar su carpeta "
            f"({exc}) para descartar que sea Grass Cache Helper NG, que sin caché de pasto deja "
            "Skyrim sin pasto.",
            nombre=nombre,
            ya_habilitado=ya_habilitado,
        ) from exc
    if not es_gch:
        return
    if ya_habilitado:
        raise GrassCacheHelperSinCacheError(
            f"No cambié el perfil '{perfil}': '{nombre}' es Grass Cache Helper NG y YA estaba "
            "habilitado, así que sigue habilitado. Sin una caché de pasto (.cgid) Skyrim queda sin "
            "pasto y sin ningún error: deshabilitalo en MO2 hasta que exista esa caché.",
            nombre=nombre,
            ya_habilitado=True,
            es_gch=True,
        )
    raise GrassCacheHelperSinCacheError(
        f"No habilité '{nombre}' en el perfil '{perfil}': es Grass Cache Helper NG y todavía no "
        "hay una caché de pasto certificada. Sin caché (.cgid) Skyrim queda sin pasto y sin "
        "ningún error. Queda instalado e inactivo hasta que exista esa caché.",
        nombre=nombre,
        es_gch=True,
    )
