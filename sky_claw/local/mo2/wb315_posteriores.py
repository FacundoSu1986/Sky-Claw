"""Salidas de las etapas 7 a 9 que pueden convivir con un Bashed Patch de WB315.

El nombre de una carpeta no alcanza. Una salida es inocua si al quitar exactamente sus filas queda
el perfil del recibo, si Wrye Bash leería los mismos recursos que antes y si ninguna lista nivelada
nueva carga antes del parche. Todo lo demás conserva el rechazo.

No se demuestra quién escribió cada archivo, sólo que no cambia el parche ya construido.
"""

from __future__ import annotations

import codecs
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sky_claw.local.mo2 import wb315_lectura, wb315_primarios
from sky_claw.local.mo2.ganadores import _clave_de_mod, _coincidencias_de_mod
from sky_claw.local.mo2.plugins_txt import codificacion_de_plugins, texto_de_plugins
from sky_claw.local.mo2.vfs_attestation import parsear_modlist_bytes
from sky_claw.local.mo2.wb315_externo import DiagnosticoIncompletoError
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools.dyndolod_guia import PLUGINS_DE_SALIDA_DE_DYNDOLOD
from sky_claw.local.tools.synthesis_runner import es_output_de_grupo
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as ESP
from sky_claw.local.validators.plugin_header import PluginHeaderError, read_plugin_header

if TYPE_CHECKING:
    from sky_claw.local.mo2.wb315_vista import Entrada

Foto = dict[str, bytes | None]

#: Plugins que puede aportar cada carpeta de ``stage_readiness.OUTPUTS_MODS_POSTERIORES``. ``None`` es la
#: familia Synthesis, que depende de los grupos configurados en la copia.
PLUGINS_POR_SALIDA: dict[str, tuple[str, ...] | None] = {
    "Synthesis Output": None,
    "Sky-Claw Synthesis Output": None,
    "SkyClaw - Grass Precache Config": (),
    "Grass Cache Helper NG": (),
    "TexGen Output": (),
    "TexGen_Output": (),
    "DynDOLOD Output": PLUGINS_DE_SALIDA_DE_DYNDOLOD,
    "DynDOLOD_Output": PLUGINS_DE_SALIDA_DE_DYNDOLOD,
}


class SalidaPosteriorError(DiagnosticoIncompletoError):
    """También se muestra a la persona. Nombra mods y plugins del perfil, nunca rutas."""


@dataclass(frozen=True, slots=True)
class Posteriores:
    """``mods`` y ``plugins`` son las filas que puede apartar quien compara huellas del perfil."""

    mods: tuple[str, ...]
    plugins: tuple[str, ...]
    activas: tuple[str, ...]
    #: Archivo que MO2 todavía no listó, o fila cuyo archivo ya no existe.
    pendientes: tuple[str, ...]


def filas(foto: Foto, archivo: str) -> list[str]:
    datos = foto[archivo]
    if not isinstance(datos, bytes) or len(datos) > 1024**2:
        raise ValueError("Captura incompleta del perfil de WB315.")
    texto = datos.decode("utf-8-sig") if archivo == "modlist.txt" else texto_de_plugins(datos)
    return [f for f in texto.splitlines() if f.strip() and not f.lstrip().startswith("#")]


def _mod(fila: str) -> str:
    """Separa el signo igual que la huella del perfil. Un segundo signo forma parte del nombre."""
    fila = fila.strip()
    return _clave_de_mod((fila[1:] if fila[0] in "+-*" else fila).strip())


def _plugin(fila: str) -> str:
    return fila.strip().removeprefix("*").strip()


def restar(foto: Foto, *, mods: Iterable[str] = (), plugins: Iterable[str] = ()) -> Foto:
    """Los demás bytes no se tocan. La comparación siguiente tiene que ver cualquier otra diferencia."""
    fuera_mods, fuera = {_clave_de_mod(m) for m in mods}, {p.lower() for p in plugins}

    def queda(archivo: str, linea: bytes, codificacion: str) -> bool:
        fila = linea.decode(codificacion)
        if not fila.strip():
            return True
        return _mod(fila) not in fuera_mods if archivo == "modlist.txt" else _plugin(fila).lower() not in fuera

    def resto(archivo: str, datos: bytes) -> bytes:
        datos = datos.removeprefix(codecs.BOM_UTF8)
        codificacion = "utf-8" if archivo == "modlist.txt" else codificacion_de_plugins(datos)
        return b"".join(f for f in datos.splitlines(keepends=True) if queda(archivo, f, codificacion))

    return {archivo: None if datos is None else resto(archivo, datos) for archivo, datos in foto.items()}


def comparar_mods(post: Foto, actual: Foto) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Carpetas del contrato que no participaron de la construcción y cuáles están encendidas.

    Una que ya estaba encendida al construir fue una fuente y sigue bajo la igualdad estricta.
    """
    fuentes = parsear_modlist_bytes(post["modlist.txt"] or b"")
    libres = {_clave_de_mod(n): n for n in PLUGINS_POR_SALIDA if not _coincidencias_de_mod(fuentes, n)}
    antes, ahora = filas(post, "modlist.txt"), filas(actual, "modlist.txt")
    if len({_mod(f) for f in ahora}) != len(ahora):
        raise SalidaPosteriorError("Hay un mod repetido en la lista de MO2.")
    if [f for f in antes if _mod(f) not in libres] != [f for f in ahora if _mod(f) not in libres]:
        raise SalidaPosteriorError(
            "La lista de mods cambió desde que se activó el parche. Sólo se reconocen las salidas de las etapas siguientes."
        )
    encendidos = parsear_modlist_bytes(actual["modlist.txt"] or b"")
    return tuple(libres.values()), tuple(encendidos[i] for n in libres for i in _coincidencias_de_mod(encendidos, n))


def _declarado(mod: str, nombre: str, grupos: tuple[str, ...]) -> bool:
    admitidos = next(v for k, v in PLUGINS_POR_SALIDA.items() if _clave_de_mod(k) == _clave_de_mod(mod))
    if admitidos is None:
        return any(es_output_de_grupo(nombre, g) for g in ("Synthesis", *grupos))
    return nombre.lower() in {a.lower() for a in admitidos}


def separar(
    recursos: dict[str, Entrada], mods_dir: Path, activas: tuple[str, ...], grupos: tuple[str, ...]
) -> tuple[dict[str, Entrada], dict[str, Entrada]]:
    """Lo que habría leído Wrye Bash y, aparte, los plugins propios de cada salida.

    Cualquier otro recurso que el motor leería, como un INI o una tabla de idioma, no se admite.
    """
    propias: dict[str, Entrada] = {}
    for mod in activas:
        for clave, entrada in recursos.items():
            if not entrada.archivo.is_relative_to(mods_dir / mod):
                continue
            if not _declarado(mod, entrada.ruta, grupos):
                raise SalidaPosteriorError(f"«{mod}» aporta «{entrada.ruta}», que no es una salida de su etapa.")
            propias[clave] = entrada
    return {k: e for k, e in recursos.items() if k not in propias}, propias


def _es_maestro(nombre: str, recursos: dict[str, Entrada]) -> bool:
    """MO2 agrupa adelante los ``.esm``, los ``.esl`` y todo lo que lleve la marca ESM."""
    if not nombre.lower().endswith(".esp"):
        return True
    entrada = recursos.get(nombre.lower())
    if entrada is None:  # El propio parche, o una fila cuyo archivo ya no existe.
        return False
    try:
        return read_plugin_header(_path(entrada.archivo)).is_master
    except PluginHeaderError as exc:
        raise SalidaPosteriorError(f"No se pudo leer el encabezado de «{nombre}».") from exc


@dataclass(frozen=True, slots=True)
class Vigente:
    """Orden actual completo, con el parche y sin las filas cuyo archivo ya no existe."""

    activos: tuple[str, ...]
    inactivos: tuple[str, ...]
    plugins: tuple[str, ...]
    pendientes: tuple[str, ...]


def _que_cambio(post: Foto, resto: Foto) -> str:
    """Si alcanza con devolver un solo plugin a su lugar, dice cuál es y dónde va.

    Al sumar un maestro, MO2 2.5.2 a veces pasa el primer plugin común al tercer lugar.
    """
    listas = [(filas(post, a), filas(resto, a)) for a in ("loadorder.txt", "plugins.txt")]
    if all(sorted(antes) == sorted(ahora) for antes, ahora in listas):
        antes, ahora = ([_plugin(f) for f in lista] for lista in listas[0])
        # En la primera diferencia falta el que se fue o sobra el que llegó. No hay otro candidato.
        for nombre in next(((a, b) for a, b in zip(antes, ahora, strict=True) if a != b), ()):
            if all([f for f in a if _plugin(f) != nombre] == [f for f in b if _plugin(f) != nombre] for a, b in listas):
                i = antes.index(nombre)
                destino = f"arriba de «{antes[i + 1]}»" if i + 1 < len(antes) else f"debajo de «{antes[i - 1]}»"
                return (
                    f"«{nombre}» cambió de lugar y el parche depende de ese orden. En el MO2 de la copia, arrastralo "
                    f"{destino}, pulsá F5 y probá de nuevo."
                )
    return "Cambió el orden o la activación de los plugins usados por el parche."


def ordenar(
    post: Foto,
    actual: Foto,
    contenido: bytes | None,
    entradas: dict[str, Entrada],
    propias: dict[str, Entrada],
    grupos: tuple[str, ...],
) -> Vigente:
    """Las fuentes conservan su orden. Un maestro nuevo va con los maestros y el resto, después del parche."""
    recursos = entradas | propias
    previos = {_plugin(f).lower() for f in filas(post, "loadorder.txt")}
    completo = [_plugin(f) for f in filas(actual, "loadorder.txt")]
    nuevos = tuple(n for n in completo if n.lower() not in previos)
    for nombre in nuevos:
        # Una fila puede sobrevivir a su archivo hasta que MO2 relea. Rechazarla impediría abrir MO2.
        if nombre.lower() not in propias and not any(_declarado(m, nombre, grupos) for m in PLUGINS_POR_SALIDA):
            raise SalidaPosteriorError(f"«{nombre}» no pertenece a una salida reconocida.")
    resto = restar(actual, plugins=nuevos)
    if any(filas(resto, a) != filas(post, a) for a in ("plugins.txt", "loadorder.txt")):
        raise SalidaPosteriorError(_que_cambio(post, resto))
    sin_parche = restar(actual, plugins=(ESP,))
    lista = wb315_primarios.SeleccionExterna(
        sin_parche["loadorder.txt"] or b"", sin_parche["plugins.txt"] or b"", contenido
    ).orden()

    parche = completo.index(ESP)
    primer_comun = next(i for i, n in enumerate(completo) if n not in nuevos and not _es_maestro(n, recursos))
    for i, nombre in enumerate(completo):
        if nombre in nuevos and not (i < primer_comun if _es_maestro(nombre, recursos) else i > parche):
            raise SalidaPosteriorError(f"«{nombre}» está fuera de lugar. Actualizá la lista de MO2 y revisá el orden.")

    apagados = set(lista.inactivos)
    presentes = [n for n in completo if n == ESP or n.lower() in recursos]
    activos = tuple(n for n in presentes if n not in apagados)
    anteriores = activos[: activos.index(ESP)]
    if set(anteriores) & set(nuevos):
        # Wrye Bash lo habría leído. Sólo es inocuo si no toca ninguna lista nivelada.
        for versiones in wb315_lectura.leer(anteriores, recursos).historial.values():
            for v in versiones:
                if v.plugin in nuevos:
                    raise SalidaPosteriorError(f"«{v.plugin}» cambia listas niveladas y carga antes del parche.")
    listados = {n.lower() for n in completo}
    return Vigente(
        activos,
        tuple(n for n in presentes if n in apagados),
        nuevos,
        tuple(n for n in nuevos if n.lower() not in recursos)
        + tuple(e.ruta for k, e in propias.items() if k not in listados),
    )
