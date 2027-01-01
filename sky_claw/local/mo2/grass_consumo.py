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

**Política por estado (PR-L, decisión del propietario sobre I-1).** La regla fija de PR-A se
reemplaza por el **invariante estructural** del estado resultante: *si GCH queda habilitado, el mod
de caché del perfil (``SkyClaw - Grass Cache [<P>]``) está habilitado una sola vez, ningún mod
habilitado de mayor prioridad le tapa ``grass/`` ni los INIs de consumo, su manifiesto es el del
certificado del perfil y sus INIs siguen diciéndole al juego que use la caché*. Reglas, en orden:

1. **Habilitar GCH** (transición) solo pasa con un :class:`PermisoDeActivacionGrass` del perfil —lo
   emite ``grass_activacion`` DESPUÉS de comprobar la caché *fresca* bajo los locks— y con el
   invariante estructural cumplido en el estado resultante. Sin permiso rige el rechazo de PR-A.
2. **Deshabilitar o quitar GCH** siempre pasa: es la vía de escape, aunque la caché falte, esté
   obsoleta o haya un journal bloqueado.
3. Con GCH ya habilitado, una escritura que **rompe o empeora** el invariante se rechaza
   (deshabilitar el mod de caché, quitarlo, taparlo con un mod de mayor prioridad).
4. **Precedente de PR-A:** si el perfil YA venía sin invariante (``consumidor_sin_cache``) y la
   escritura no toca las líneas de GCH ni del mod de caché, pasa: rechazarla no devuelve la
   seguridad (GCH sigue activo) y solo traba operaciones ajenas.

La *frescura* completa se exige al ACTIVAR (regla 1), no en cada escritura: una caché que se vuelve
obsoleta por un cambio de ``plugins.txt`` la reporta ``estado_grass``, no bloquea instalar otro mod.
Este módulo no importa ``vfs`` para que el embudo pueda importarlo sin ciclos; la lectura del
certificado se importa al usarla.
"""

from __future__ import annotations

import os
import pathlib
from collections.abc import Iterable
from dataclasses import dataclass

from sky_claw.local.mo2.ganadores import _coincidencias_de_mod
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes

__all__ = [
    "GCH_DLL_REL",
    "GrassCacheHelperSinCacheError",
    "PermisoDeActivacionGrass",
    "contiene_grass_cache_helper",
    "entradas_del_modlist",
    "es_gch_o_no_inspeccionable",
    "fallas_estructurales",
    "mods_que_tapan",
    "provee_capa_de_pasto",
    "exigir_registro_permitido",
    "exigir_transicion_permitida",
    "fallas_de_los_inis",
    "mods_habilitados",
    "mods_habilitados_con_gch",
    "resolver_carpeta_de_mod",
]

#: Ruta relativa de la DLL de Grass Cache Helper NG dentro de la carpeta de un mod de MO2.
GCH_DLL_REL: tuple[str, ...] = ("SKSE", "Plugins", "GrassCacheHelperNG.dll")


#: Capas que un mod de mayor prioridad no puede proveer sin tapar al mod de caché (comparación sin mayúsculas).
_INI_DE_NGIO = "GrassControl.ini"
_INIS_DE_CONSUMO: tuple[str, ...] = (_INI_DE_NGIO, "GrassCacheHelperNG.ini")


@dataclass(frozen=True)
class PermisoDeActivacionGrass:
    """Autorización para que UNA escritura habilite GCH en ``perfil``.

    Solo la construye ``grass_activacion`` después de verificar, bajo ``grass-cache`` → ``load-order``,
    que la caché está certificada, fresca y publicada (censo por AST en ``tests/test_grass_activacion.py``).
    El embudo igual re-verifica el invariante estructural del estado resultante.
    """

    perfil: str
    run_id: str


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


def entradas_del_modlist(lineas: Iterable[str]) -> list[tuple[str, str]]:
    """``(signo, nombre)`` de cada entrada ``+``/``-`` en orden físico (mayor prioridad primero)."""
    entradas: list[tuple[str, str]] = []
    for cruda in lineas:
        linea = cruda.strip()
        if linea[:1] in {"+", "-"} and linea[1:].strip():
            entradas.append((linea[0], linea[1:].strip()))
    return entradas


def provee_capa_de_pasto(carpeta: pathlib.Path) -> bool:
    """``True`` si el mod trae ``grass/`` o un INI de consumo en ``SKSE/Plugins`` (sin distinguir mayúsculas)."""
    # Lector único (I-4), variante estricta: un mod que no se puede listar propaga ``OSError`` (fail-closed).
    from sky_claw.local.mo2.grass_overlay import carpeta_grass_estricta  # diferido: grass_overlay importa este módulo

    if carpeta_grass_estricta(carpeta).is_dir():
        return True
    skse = _hijo_sin_mayusculas(carpeta, "SKSE", directorio=True)
    plugins = _hijo_sin_mayusculas(skse, "Plugins", directorio=True) if skse is not None else None
    if plugins is None:
        return False
    return any(_hijo_sin_mayusculas(plugins, ini, directorio=False) is not None for ini in _INIS_DE_CONSUMO)


def es_gch_o_no_inspeccionable(mods_dir: pathlib.Path, nombre: str) -> bool:
    """``True`` si la carpeta del mod trae GCH o no se pudo inspeccionar (fail-closed)."""
    try:
        carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
        return carpeta is not None and contiene_grass_cache_helper(carpeta)
    except OSError:
        return True  # fail-closed: «no lo pude mirar» cuenta como GCH


class _ModDeCacheNoHabilitadoError(LookupError):
    """El mod de caché no figura habilitado en el estado evaluado."""


def mods_que_tapan(lineas: Iterable[str], *, mods_dir: pathlib.Path, mod: str) -> tuple[str, ...]:
    """Mods habilitados de MAYOR prioridad que ``mod`` que proveen ``grass/`` o un INI de consumo.

    Prioridad por el parser canónico (``parsear_modlist_bytes``: orden creciente, un mod repetido falla cerrado,
    #852) e identidad por la primitiva canónica (``_coincidencias_de_mod``). ``OSError`` al inspeccionar una
    carpeta y ``VfsAttestationError`` ante un perfil ambiguo se propagan (fail-closed).

    Raises:
        _ModDeCacheNoHabilitadoError: ``mod`` no está habilitado.
    """
    captura = "".join(f"{linea.rstrip(chr(13) + chr(10))}\n" for linea in lineas).encode("utf-8")
    habilitadas = parsear_modlist_bytes(captura)
    indices = _coincidencias_de_mod(habilitadas, mod)
    if not indices:
        raise _ModDeCacheNoHabilitadoError(mod)
    tapan: list[str] = []
    for nombre in habilitadas[indices[-1] + 1 :]:
        carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
        if carpeta is not None and provee_capa_de_pasto(carpeta):
            tapan.append(nombre)
    return tuple(tapan)


def fallas_de_los_inis(carpeta_del_mod: pathlib.Path) -> list[str]:
    """Por qué los INIs de consumo del mod de caché no harían que el juego use la caché (vacío: están bien).

    Con ``Use-grass-cache`` apagada el juego ignora los ``.cgid``. Con ``Only-load-from-cache`` encendida, o con
    ``SetGrassLoadCreate`` distinto de 0, una celda sin caché queda sin pasto y sin ningún error.
    """
    from sky_claw.local.tools.gch_ini import parsear_gch_ini  # import diferido: sin ciclos con ``vfs``
    from sky_claw.local.tools.grass_ini import GrassIniError, parsear_grasscontrol_ini

    skse = _hijo_sin_mayusculas(carpeta_del_mod, "SKSE", directorio=True)
    plugins = _hijo_sin_mayusculas(skse, "Plugins", directorio=True) if skse is not None else None
    fallas: list[str] = []
    for nombre in _INIS_DE_CONSUMO:
        ini = _hijo_sin_mayusculas(plugins, nombre, directorio=False) if plugins is not None else None
        if ini is None:
            fallas.append(f"al mod de caché le falta {nombre}")
            continue
        try:
            texto = ini.read_bytes().decode("utf-8-sig")
            if nombre == _INI_DE_NGIO:
                control = parsear_grasscontrol_ini(texto)
                usadas = {
                    "Use-grass-cache": control.use_grass_cache,
                    "Only-load-from-cache": not control.only_load_from_cache,
                }
            else:
                usadas = {"SetGrassLoadCreate": parsear_gch_ini(texto).set_grass_load_create == 0}
        except (UnicodeDecodeError, GrassIniError) as exc:
            fallas.append(f"{nombre} del mod de caché no es válido: {exc}")
            continue
        if cambiadas := [clave for clave, como_se_publico in usadas.items() if not como_se_publico]:
            fallas.append(f"{nombre} del mod de caché cambió desde que se publicó: {', '.join(cambiadas)}")
    return fallas


def fallas_estructurales(lineas: Iterable[str], *, mods_dir: pathlib.Path, perfil: str) -> tuple[str, ...]:
    """Por qué el estado ``lineas`` NO cumple el invariante estructural del mod de caché de ``perfil``.

    Vacío = cumple: el mod de caché está habilitado una sola vez, ningún mod habilitado de mayor prioridad
    provee ``grass/`` ni los INIs de consumo, el manifiesto del mod es el del certificado del perfil (se
    compara el manifiesto, no se re-hashean los ``.cgid``: eso lo hace la activación bajo los locks) y sus
    INIs siguen como se publicaron en lo que decide si el juego usa la caché.
    """
    from sky_claw.local.tools import grass_publicacion as gp  # import diferido: sin ciclos con ``vfs``

    try:
        mod = gp.nombre_del_mod(perfil)
    except ValueError as exc:
        return (f"el perfil no admite mod de caché: {exc}",)
    try:
        fallas = [
            f"'{nombre}' tiene mayor prioridad y tapa al mod de caché"
            for nombre in mods_que_tapan(lineas, mods_dir=mods_dir, mod=mod)
        ]
    except _ModDeCacheNoHabilitadoError:
        return (f"el mod de caché '{mod}' no está habilitado",)
    except (VfsAttestationError, OSError) as exc:
        return (f"la prioridad del perfil no es afirmable: {exc}",)
    try:
        certificado = gp.leer_certificado(mods_dir=mods_dir, perfil=perfil)
        carpeta_del_mod = resolver_carpeta_de_mod(mods_dir, mod)
        if carpeta_del_mod is None:
            fallas.append(f"el mod de caché '{mod}' no está en mods/")
        else:
            if gp.leer_manifiesto_del_mod(carpeta_del_mod) != certificado.manifiesto:
                fallas.append(f"el manifiesto de '{mod}' no es el del certificado")
            fallas.extend(fallas_de_los_inis(carpeta_del_mod))
    except gp.CertificadoGrassError as exc:
        fallas.append(f"sin certificado válido: {exc}")
    except OSError as exc:
        fallas.append(f"el mod de caché no es verificable: {exc}")
    return tuple(fallas)


def _lineas_criticas(lineas: Iterable[str], mods_dir: pathlib.Path, perfil: str) -> tuple[tuple[str, str], ...]:
    """Entradas de GCH (o no inspeccionables) y del mod de caché, con signo y en orden físico."""
    from sky_claw.local.tools import grass_publicacion as gp

    try:
        mod = gp.nombre_del_mod(perfil).lower()
    except ValueError:
        mod = None
    return tuple(
        (signo, nombre.lower())
        for signo, nombre in entradas_del_modlist(lineas)
        if nombre.lower() == mod or es_gch_o_no_inspeccionable(mods_dir, nombre)
    )


def _solo_apaga_gch(antes: list[str], despues: list[str], mods_dir: pathlib.Path, perfil: str) -> bool:
    """Compensación de una sola entrada. La DLL física sigue activa y la caché no se toca."""
    from sky_claw.local.tools import grass_publicacion as gp

    habilitados = mods_habilitados(antes)
    retirados = habilitados.keys() - mods_habilitados(despues).keys()
    if len(retirados) != 1:
        return False
    clave = next(iter(retirados))
    try:
        if clave == gp.nombre_del_mod(perfil).lower():
            return False
        from sky_claw.local.mo2.grass_overlay import carpeta_grass_estricta

        carpeta = resolver_carpeta_de_mod(mods_dir, habilitados[clave])
        if carpeta is None or not contiene_grass_cache_helper(carpeta) or carpeta_grass_estricta(carpeta).is_dir():
            return False
    except (ValueError, OSError):
        return False
    previas = entradas_del_modlist(antes)
    finales = entradas_del_modlist(despues)
    return finales == [(s, n) for s, n in previas if n.lower() != clave] or finales == [
        ("-" if n.lower() == clave else s, n) for s, n in previas
    ]


def _permiso_vale(permiso: PermisoDeActivacionGrass | None, perfil: str) -> bool:
    return isinstance(permiso, PermisoDeActivacionGrass) and permiso.perfil.lower() == perfil.lower()


def exigir_transicion_permitida(
    *,
    antes: Iterable[str],
    despues: Iterable[str],
    data_root: pathlib.Path,
    game_path: pathlib.Path | None,
    mods_dir: pathlib.Path,
    perfil: str,
    permiso: PermisoDeActivacionGrass | None = None,
) -> None:
    """Política por estado del embudo (ver el docstring del módulo, reglas 1–4).

    Raises:
        GrassCacheHelperSinCacheError: con el nombre del mod y el motivo en español.
    """
    from sky_claw.local.mo2.grass_overlay import capas_gch_fisicas

    try:
        fisicas = capas_gch_fisicas(data_root, game_path)
    except OSError as exc:
        raise GrassCacheHelperSinCacheError(
            f"No pude verificar Grass Cache Helper NG en Data y overwrite: {exc}"
        ) from exc
    if fisicas and _permiso_vale(permiso, perfil):
        raise GrassCacheHelperSinCacheError(f"No activé Grass Cache Helper NG: DLL física en {', '.join(fisicas)}.")
    antes = list(antes)
    despues = list(despues)
    habilitados_antes = mods_habilitados(antes)
    nuevos = [nombre for clave, nombre in mods_habilitados(despues).items() if clave not in habilitados_antes]
    gch_nuevos: list[str] = []
    for nombre in nuevos:
        if not _permiso_vale(permiso, perfil):
            # Regla de PR-A: sin permiso, habilitar GCH (o algo no inspeccionable) se rechaza.
            exigir_registro_permitido(nombre=nombre, mods_dir=mods_dir, perfil=perfil, lineas_actuales=antes)
            continue
        try:
            carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
            es_gch = carpeta is not None and contiene_grass_cache_helper(carpeta)
        except OSError as exc:
            raise GrassCacheHelperSinCacheError(
                f"No habilité '{nombre}' en el perfil '{perfil}': no pude inspeccionar su carpeta ({exc}).",
                nombre=nombre,
            ) from exc
        if es_gch:
            gch_nuevos.append(nombre)

    gch_despues = [n for n in mods_habilitados(despues).values() if es_gch_o_no_inspeccionable(mods_dir, n)]
    if not gch_despues and not fisicas:
        return  # regla 2: sin GCH habilitado no hay nada que exigir (deshabilitarlo siempre pasa)
    fallas = fallas_estructurales(despues, mods_dir=mods_dir, perfil=perfil)
    if not fallas:
        return
    if gch_nuevos:
        raise GrassCacheHelperSinCacheError(
            f"No habilité Grass Cache Helper NG en el perfil '{perfil}': el mod de caché no está listo "
            f"({'; '.join(fallas)}). Queda instalado e inactivo.",
            nombre=gch_nuevos[0],
            es_gch=True,
        )
    # Regla 4 (precedente de PR-A): el perfil ya venía roto y la escritura no toca lo crítico.
    if fallas_estructurales(antes, mods_dir=mods_dir, perfil=perfil):
        if _lineas_criticas(antes, mods_dir, perfil) == _lineas_criticas(despues, mods_dir, perfil):
            return
        if fisicas and _solo_apaga_gch(antes, despues, mods_dir, perfil):
            return
    if fisicas:
        raise GrassCacheHelperSinCacheError(
            f"No cambié el perfil '{perfil}': Grass Cache Helper NG sigue activo en {', '.join(fisicas)} "
            f"y perdería su caché ({'; '.join(fallas)}). El modlist no apaga esa DLL."
        )
    raise GrassCacheHelperSinCacheError(
        f"No cambié el perfil '{perfil}': Grass Cache Helper NG sigue habilitado y esta escritura dejaría al "
        f"juego sin su caché de pasto ({'; '.join(fallas)}). Deshabilitá Grass Cache Helper NG primero: eso "
        "siempre se permite.",
        nombre=gch_despues[0],
        ya_habilitado=True,
        es_gch=True,
    )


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
