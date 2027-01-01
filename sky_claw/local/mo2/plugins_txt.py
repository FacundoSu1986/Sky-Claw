"""Con qué codificación se guardó un ``plugins.txt``/``loadorder.txt``. Hoja sin dependencias del repo.

MO2 escribe ``plugins.txt`` con la página de códigos de Windows (``QStringConverter::Encoding::System`` en
``CreationGamePlugins::writePluginList``) y LOOT en Windows-1252. Un plugin con acento o eñe deja entonces un
archivo que NO es UTF-8 válido y está sano: leerlo como UTF-8 estricto frena las etapas, y con ``replace`` rompe
el nombre y ya no coincide con el archivo de ``Data``. Otras páginas de códigos (cp1250, cp1251) no se reconocen:
se leen como cp1252.

Todo lector que necesite los NOMBRES pasa por acá. Los que sólo comparan identidad de bytes
(``vfs_attestation``, ``grass_publicacion``) usan ``latin-1`` a propósito y no cambian. ``modlist.txt`` no entra:
MO2 lo escribe en UTF-8.
"""

from __future__ import annotations

import codecs

__all__ = ["codificacion_de_plugins", "texto_de_plugins", "texto_de_plugins_tolerante"]


def codificacion_de_plugins(datos: bytes) -> str:
    """``utf-8`` o ``cp1252``, decidido por el archivo ENTERO (una lista no mezcla codificaciones).

    Raises:
        UnicodeDecodeError: no es ninguna de las dos: un byte sin letra en cp1252 o un NUL (UTF-16, archivo roto).
    """
    if b"\0" in datos:
        nul = datos.index(b"\0")
        raise UnicodeDecodeError("utf-8", datos, nul, nul + 1, "NUL en una lista de plugins")
    try:
        datos.decode("utf-8")
    except UnicodeDecodeError:
        datos.decode("cp1252")
        return "cp1252"
    return "utf-8"


def texto_de_plugins(datos: bytes) -> str:
    """La lista como texto, sin BOM. Lanza ``UnicodeDecodeError`` si no se puede leer entera."""
    datos = datos.removeprefix(codecs.BOM_UTF8)
    return datos.decode(codificacion_de_plugins(datos))


def texto_de_plugins_tolerante(datos: bytes) -> str:
    """Como :func:`texto_de_plugins`, para quien prefiere un nombre roto antes que perder la lista entera."""
    sin_bom = datos.removeprefix(codecs.BOM_UTF8)
    try:
        return sin_bom.decode("utf-8")
    except UnicodeDecodeError:
        como_utf8 = sin_bom.decode("utf-8", errors="replace")
    rotos = como_utf8.count("\ufffd")
    enteros = sum(not letra.isascii() for letra in como_utf8) - rotos
    # Es una lista UTF-8 dañada, y leerla como cp1252 rompería todos los acentos sanos, si trae BOM, una letra
    # ``À``-``ÿ`` entera (en cp1252 sería ``Ã`` más un símbolo) o más letras enteras que bytes rotos. Una secuencia
    # válida sola no alcanza: ``É…`` en una lista sana de Windows también lo es.
    acentuada = any("À" <= letra <= "ÿ" for letra in como_utf8)
    if len(sin_bom) != len(datos) or acentuada or enteros > rotos:
        return como_utf8
    try:
        return texto_de_plugins(datos)
    except UnicodeDecodeError:
        return como_utf8 if enteros else sin_bom.decode("cp1252", errors="replace")
