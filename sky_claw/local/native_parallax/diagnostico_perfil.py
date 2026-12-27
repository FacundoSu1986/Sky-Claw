"""¿Qué gana, en el perfil de MO2, la entrada y la salida de un mod? Una sola respuesta, de SOLO lectura (NP-A0g, antes en ``cli.py``).

El generador nativo mide ``textures/.../x_n.dds`` y publica ``x_p.dds``. Medir una normal que otro mod tapa produce un mapa para una
textura que el juego no va a ver, y publicar una salida que un mod de control tapa fue lo que enmascaró el producto en el rig real
(#792 H12). El reverso tampoco se ve solo: si otro mod ya trae su ``x_p.dds``, publicar el nuestro con más prioridad reemplaza en el
juego el mapa de su autor. Este módulo compara lo que el generador mediría y publicaría con lo que el overlay del perfil entrega de
verdad, y lo dice: el resolutor de ganadores (``mo2/ganadores.py``) contesta quién provee cada ruta; acá se decide qué de eso es un problema.

Lo comparten TODAS las superficies que lo muestran (la línea de comandos ``perfil`` y ``generar``, el agente LLM y el dispatcher de la
GUI): ninguna resuelve el perfil ni el veredicto por su cuenta, porque cada una contestaría distinto. Por eso no importa ``cli.py``
(arrastra el lote, el exportador y la CLI) y el censo de quién llama al resolutor está congelado
(``tests/test_native_parallax_diagnostico_perfil.py``).

**Lo que NO hace:** no escribe, no toca el lote ni el exportador, no lee el contenido de las texturas más que para identificarlas
(lo hace ``provider.py``) y no prueba lo que se ve en el juego. Es una vista ESTRUCTURAL del ``modlist.txt``: no prueba que USVFS mapee
lo resuelto ni considera el game data físico. Falla cerrado (``PerfilError``) ante cualquier cosa que no permita afirmar quién gana.

El orden del ``modlist.txt`` es el de MO2: la primera línea habilitada es la de MAYOR prioridad; ``read_enabled_mods`` lo invierte a
prioridad creciente (el último gana) y ``overwrite`` gana a todo mod.
"""

from __future__ import annotations

import dataclasses
import pathlib
from collections.abc import Sequence
from typing import Any, Final

from sky_claw.app.security.path_validator import PathViolationError, assert_safe_component
from sky_claw.local.mo2.ganadores import CAPA_OVERWRITE, GanadoresDelPerfil, GanadoresError, indexar_ganadores
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, read_enabled_mods
from sky_claw.local.native_parallax.output import NOMBRE_DEL_MOD_DE_SALIDA
from sky_claw.local.native_parallax.plugin_relieve import CARPETA_DE_PLUGINS_SKSE
from sky_claw.local.native_parallax.provider import (
    MOTIVOS_QUE_DEJAN_LO_NO_OBSERVADO,
    DemasiadosArchivosError,
    NormalDescubierta,
    RaizInvalidaError,
    descubrir_normales,
)

__all__ = [
    "ALCANCE_DEL_DIAGNOSTICO",
    "MAXIMO_DE_ARCHIVOS_DE_ENTRADA",
    "MAXIMO_DE_HALLAZGOS_EN_EL_RESULTADO",
    "SUFIJO_DE_ENTRADA",
    "TIPOS_QUE_IMPIDEN_MEDIR",
    "TIPO_SALIDA_NO_HABILITADA",
    "TIPO_SALIDA_TAPADA",
    "TIPO_TAPA_PARALLAX_AJENO",
    "Hallazgo",
    "InformeDelPerfil",
    "PerfilError",
    "PerfilResuelto",
    "cargar_mallas_del_perfil",
    "cargar_perfil",
    "cargar_plugin_del_perfil",
    "descubrir_normales_del_mod",
    "diagnosticar_perfil",
    "diagnostico_como_resultado",
    "hallazgos_del_perfil",
    "linea_de_hallazgo",
    "texto_de_omision",
]

#: Tope de archivos de entrada de la herramienta (más bajo que el del proveedor: es una herramienta experimental para un rig).
MAXIMO_DE_ARCHIVOS_DE_ENTRADA: Final = 10_000
SUFIJO_DE_ENTRADA: Final = "_n.dds"
_SUFIJO_DE_SALIDA: Final = "_p.dds"

#: Tope de hallazgos que un resultado de tool lleva por dentro: el agente LLM lo lee en su contexto y la GUI lo muestra. El total real
#: viaja siempre en ``n_hallazgos``.
MAXIMO_DE_HALLAZGOS_EN_EL_RESULTADO: Final = 50

#: Lo que el diagnóstico prueba y lo que no: viaja en cada resultado para que ninguna superficie lo presente como una prueba in-game.
ALCANCE_DEL_DIAGNOSTICO: Final = (
    "Vista estructural del modlist.txt del perfil (prioridad de MO2 + archivos sueltos de cada mod: no mira dentro de los .bsa). No "
    "prueba que USVFS mapee lo resuelto ni considera el game data físico, ni lo que se ve en el juego."
)

#: Hallazgos de la ENTRADA: la textura no se mide (otro mod la tapa, o el overlay no la entrega).
TIPOS_QUE_IMPIDEN_MEDIR: Final = frozenset({"ENTRADA TAPADA", "ENTRADA FUERA DEL OVERLAY"})

#: Hallazgos de la SALIDA. En los dos primeros se publicaría, pero el juego no cargaría lo publicado (otra capa de mayor prioridad gana
#: la ruta, o el mod de salida no está habilitado). El tercero es el reverso: se cargaría, en lugar del ``*_p.dds`` que ya trae otro mod.
#: Los dueños del texto son estas constantes, para que quien decide con ellos no dependa de un literal.
TIPO_SALIDA_NO_HABILITADA: Final = "SALIDA NO HABILITADA"
TIPO_SALIDA_TAPADA: Final = "SALIDA TAPADA"
TIPO_TAPA_PARALLAX_AJENO: Final = "TAPA EL PARALLAX DE OTRO MOD"


class PerfilError(Exception):
    """El perfil no permite afirmar quién gana (modlist ilegible, mod ausente o ambiguo, enumeración incompleta…)."""


@dataclasses.dataclass(frozen=True)
class Hallazgo:
    """Una ruta que el overlay del perfil no entrega como el generador supone, o que la salida le tapa a otro mod."""

    tipo: str
    ruta: str
    detalle: str


@dataclasses.dataclass(frozen=True)
class InformeDelPerfil:
    """El resultado de ``diagnosticar_perfil``: inmutable, para que cada superficie lo serialice o lo recorte sin alterarlo."""

    perfil: str
    mod: str
    n_habilitados: int
    n_texturas: int
    hallazgos: tuple[Hallazgo, ...]


@dataclasses.dataclass(frozen=True)
class PerfilResuelto:
    """El perfil de MO2 ya leído: los mods habilitados (prioridad creciente), el mod elegido y quién gana cada ruta."""

    enabled: tuple[str, ...]
    mod: str
    carpeta_del_mod: pathlib.Path
    indice: GanadoresDelPerfil


def texto_de_omision(ruta: str, detalle: str) -> str:
    return f"{ruta}: {detalle}"


def linea_de_hallazgo(h: Hallazgo) -> str:
    return f"  [{h.tipo}] {h.ruta}: {h.detalle}"


def descubrir_normales_del_mod(
    carpeta: pathlib.Path,
    *,
    exigir_completa: bool = False,
    maximo_de_archivos: int = MAXIMO_DE_ARCHIVOS_DE_ENTRADA,
) -> tuple[list[NormalDescubierta], list[str]]:
    """Los ``*_n.dds`` bajo ``<carpeta>/textures`` y los motivos por los que se omitió algo. Solo lee.

    Adaptador delgado de ``provider.descubrir_normales``: traduce sus errores a ``PerfilError`` y sus omisiones a una línea de texto
    cada una.

    ``exigir_completa``: una carpeta que no se pudo leer o una entrada que no se pudo inspeccionar levanta ``PerfilError`` en vez de
    omitirse. Lo pide quien actúa sobre lo que NO figura (retirar salidas) o quien declara «nada tapado»: sin ver una carpeta no se sabe
    qué hay en ella. Las omisiones deliberadas (enlaces, un ``*_p.dds`` autoral, rutas inadmisibles, duplicados) no son errores de
    lectura y no la hacen fallar (``Descubrimiento.completo``).
    """
    try:
        descubrimiento = descubrir_normales(carpeta, maximo_de_archivos=maximo_de_archivos)
    except (RaizInvalidaError, DemasiadosArchivosError) as exc:
        raise PerfilError(str(exc)) from exc
    if exigir_completa and not descubrimiento.completo:
        sin_ver = "; ".join(
            texto_de_omision(o.ruta_de_origen, o.detalle)
            for o in descubrimiento.omitidas
            if o.motivo in MOTIVOS_QUE_DEJAN_LO_NO_OBSERVADO
        )
        raise PerfilError(
            f"la enumeración quedó incompleta (lo que no se pudo ver no se puede dar por ausente): {sin_ver}"
        )
    return list(descubrimiento.normales), [
        texto_de_omision(o.ruta_de_origen, o.detalle) for o in descubrimiento.omitidas
    ]


def _prioridades(enabled: Sequence[str]) -> dict[str, int]:
    """Prioridad creciente por nombre (sin mayúsculas, como el resto del repo); ``overwrite`` gana a todo mod."""
    prioridades = {nombre.lower(): indice for indice, nombre in enumerate(enabled)}
    prioridades[CAPA_OVERWRITE] = len(enabled)
    return prioridades


def _tapa_el_parallax_de(otra: str, ruta: str, *, habilitada: bool) -> Hallazgo:
    detalle = (
        f"{otra!r} ya trae el suyo y la salida tiene más prioridad: el juego usaría el de Sky-Claw"
        if habilitada
        else f"{otra!r} ya trae el suyo: si la salida queda con más prioridad, el juego usaría el de Sky-Claw"
    )
    return Hallazgo(TIPO_TAPA_PARALLAX_AJENO, ruta, detalle)


def hallazgos_del_perfil(
    indice: GanadoresDelPerfil, enabled: Sequence[str], mod: str, normales: Sequence[NormalDescubierta]
) -> list[Hallazgo]:
    """Compara, por cada normal, lo que el generador mediría y publicaría con lo que el overlay entrega de verdad.

    - Entrada: la ruta ``*_n.dds`` debe resolverse a ``mod``; si la gana otra capa (o ninguna: está oculta), medir ese archivo
      produciría un mapa para una textura que el juego no va a ver.
    - Salida: si otra capa ya trae ese ``*_p.dds``, una de las dos se pierde. Si es de MAYOR prioridad que el mod de salida, la nuestra
      (#792 H12). Si es de menor, la SUYA: el juego usaría el mapa automático en lugar del que hizo otro autor, y eso también se dice.
      El otro autor puede ser el del propio ``mod``: si una versión nueva trae su ``*_p.dds``, esa normal ya no figura en ``normales``,
      pero lo que publicó una corrida anterior le sigue ganando.

    Los avisos de lo que tapa la salida van al final: pueden ser cientos, y quien recorta la lista no debe perder por ellos lo que
    impide medir o publicar.
    """
    prioridades = _prioridades(enabled)
    salida = NOMBRE_DEL_MOD_DE_SALIDA.lower()
    habilitada = salida in prioridades
    hallazgos: list[Hallazgo] = []
    tapa_a_otros: list[Hallazgo] = []
    if not habilitada:
        hallazgos.append(
            Hallazgo(
                TIPO_SALIDA_NO_HABILITADA,
                NOMBRE_DEL_MOD_DE_SALIDA,
                "el mod de salida no está habilitado en el perfil: lo que se publique ahí no se cargaría",
            )
        )
    for normal in normales:
        ganador_n = indice.ganador(normal.ruta_de_origen)
        se_mide = ganador_n is not None and ganador_n.capa.lower() == mod.lower()
        if ganador_n is None:
            hallazgos.append(
                Hallazgo(
                    "ENTRADA FUERA DEL OVERLAY",
                    normal.ruta_de_origen,
                    "ninguna capa la entrega (¿oculta con .mohidden?): el juego no la ve",
                )
            )
        elif not se_mide:
            hallazgos.append(
                Hallazgo("ENTRADA TAPADA", normal.ruta_de_origen, f"la gana {ganador_n.capa!r}, no {mod!r}")
            )
        ganador_p = indice.ganador(normal.ruta_de_salida)
        if ganador_p is None:
            continue
        ya_gana_la_nuestra = ganador_p.capa.lower() == salida
        otra = indice.capa_tapada(normal.ruta_de_salida) if ya_gana_la_nuestra else ganador_p.capa
        if otra is None:
            continue
        # ``overwrite`` le gana a todo mod: también al de salida cuando se lo habilite.
        if otra.lower() == CAPA_OVERWRITE or (habilitada and prioridades[otra.lower()] > prioridades[salida]):
            hallazgos.append(
                Hallazgo(
                    TIPO_SALIDA_TAPADA,
                    normal.ruta_de_salida,
                    f"la gana {otra!r}, que tiene más prioridad que {NOMBRE_DEL_MOD_DE_SALIDA!r}",
                )
            )
        # Lo que no se mide no se publica; pero lo que publicó una corrida anterior sigue tapando.
        elif se_mide or ya_gana_la_nuestra:
            tapa_a_otros.append(_tapa_el_parallax_de(otra, normal.ruta_de_salida, habilitada=habilitada))
    # Lo ya publicado para las texturas de este mod que no están en ``normales``. Las de otros mods se dicen al revisar esos.
    revisadas = {normal.ruta_de_salida.lower() for normal in normales}
    for ruta, otra in indice.tapadas_por(salida):
        if ruta.lower() in revisadas or not ruta.lower().endswith(_SUFIJO_DE_SALIDA):
            continue
        ganador_n = indice.ganador(ruta[: -len(_SUFIJO_DE_SALIDA)] + SUFIJO_DE_ENTRADA)
        if mod.lower() in (otra.lower(), None if ganador_n is None else ganador_n.capa.lower()):
            tapa_a_otros.append(_tapa_el_parallax_de(otra, ruta, habilitada=True))
    return [*hallazgos, *tapa_a_otros]


def cargar_perfil(*, mods_dir: pathlib.Path, data_root: pathlib.Path, perfil: str, mod: str) -> PerfilResuelto:
    """LA resolución del perfil que comparten todas las superficies: si cada una la hiciera por su cuenta contestarían distinto (el
    hermano). Falla cerrado con ``PerfilError`` ante cualquier cosa que no permita afirmar quién gana.

    ``perfil`` tiene que ser UNA carpeta de ``<data>/profiles``: un nombre que se sale (``..``, un separador, un NUL) leería el
    ``modlist.txt`` de otra carpeta y lo daría por el del perfil. El nombre llega de afuera (argumento de la CLI, parámetro de una
    superficie), así que se valida acá y no en cada consumidor.
    """
    try:
        assert_safe_component(perfil, field="perfil")
    except PathViolationError as exc:
        raise PerfilError(f"nombre de perfil inválido: {exc}") from exc
    try:
        enabled = read_enabled_mods(data_root / "profiles" / perfil / "modlist.txt")
        elegido = next((m for m in enabled if m.lower() == mod.lower()), None)
        if elegido is None:
            raise PerfilError(f"el mod {mod!r} no está habilitado en el perfil {perfil!r}")
        if elegido.lower() == NOMBRE_DEL_MOD_DE_SALIDA.lower():
            raise PerfilError(
                f"{elegido!r} es el mod de salida del generador: indicá el mod de texturas que se quiere revisar"
            )
        indice = indexar_ganadores(mods_dir=mods_dir, data_root=data_root, enabled=enabled)
    except (VfsAttestationError, GanadoresError) as exc:
        raise PerfilError(str(exc)) from exc
    # El nombre sale de ``enabled`` (ya validado como UNA carpeta por el resolutor): no se une lo que escribió el operador.
    return PerfilResuelto(enabled=enabled, mod=elegido, carpeta_del_mod=mods_dir / elegido, indice=indice)


def cargar_mallas_del_perfil(
    *, mods_dir: pathlib.Path, data_root: pathlib.Path, resuelto: PerfilResuelto, maximo_de_archivos: int
) -> GanadoresDelPerfil:
    """Quién gana cada archivo bajo ``meshes/`` del perfil ya resuelto (NP-A0j): el índice de las mallas que el juego de verdad carga.

    Es el segundo uso del resolutor de ganadores y vive acá, junto al de las texturas, porque el resolutor se llama SOLO desde este
    módulo (ancla por AST): quien lo llamara por su cuenta contestaría distinto. Falla cerrado con ``PerfilError``; pasarse del tope
    no devuelve un índice a medias.
    """
    try:
        return indexar_ganadores(
            mods_dir=mods_dir,
            data_root=data_root,
            enabled=resuelto.enabled,
            prefijo="meshes",
            maximo_de_archivos=maximo_de_archivos,
        )
    except GanadoresError as exc:
        raise PerfilError(f"no se pudo resolver las mallas del perfil (no se evalúan mallas a medias): {exc}") from exc


def cargar_plugin_del_perfil(
    *, mods_dir: pathlib.Path, data_root: pathlib.Path, resuelto: PerfilResuelto, maximo_de_archivos: int
) -> GanadoresDelPerfil:
    """Quién gana cada archivo bajo ``SKSE/Plugins`` del perfil ya resuelto (#834 ítem 3): de ahí salen el INI y la DLL del plugin de relieve.

    Tercer uso del resolutor de ganadores y vive acá por la misma razón que los otros dos (ancla por AST: lo llama SOLO este módulo). Falla
    cerrado con ``PerfilError``; quien lo consume decide qué hacer con lo que no pudo ver (la elegibilidad lo trata como «no determinado»).
    """
    try:
        return indexar_ganadores(
            mods_dir=mods_dir,
            data_root=data_root,
            enabled=resuelto.enabled,
            prefijo=CARPETA_DE_PLUGINS_SKSE,
            maximo_de_archivos=maximo_de_archivos,
        )
    except GanadoresError as exc:
        raise PerfilError(f"no se pudo resolver SKSE/Plugins del perfil: {exc}") from exc


def diagnosticar_perfil(
    *,
    mods_dir: pathlib.Path,
    data_root: pathlib.Path,
    perfil: str,
    mod: str,
    maximo_de_archivos: int = MAXIMO_DE_ARCHIVOS_DE_ENTRADA,
) -> InformeDelPerfil:
    """El diagnóstico completo de un mod: resuelve el perfil, enumera SUS normales y compara con lo que el overlay entrega.

    Síncrono y de solo lectura: quien lo llame desde código async lo corre en un hilo (``asyncio.to_thread``): enumera y hashea las
    normales del mod y recorre el overlay entero. Completa o nada: una textura que no se pudo leer no se puede dar por «no tapada»,
    y revisar cero texturas no es «nada tapado» (es el hermano de ``generar``, que lo rechaza). Con cero texturas solo contesta si
    encontró algo que decir: que la salida tapa el parallax que el mod ahora trae para todas las suyas.
    """
    resuelto = cargar_perfil(mods_dir=mods_dir, data_root=data_root, perfil=perfil, mod=mod)
    normales, _omitidas = descubrir_normales_del_mod(
        resuelto.carpeta_del_mod, exigir_completa=True, maximo_de_archivos=maximo_de_archivos
    )
    hallazgos = hallazgos_del_perfil(resuelto.indice, resuelto.enabled, resuelto.mod, normales)
    if not normales and not any(h.tipo == TIPO_TAPA_PARALLAX_AJENO for h in hallazgos):
        raise PerfilError(
            f"no encontré ningún *{SUFIJO_DE_ENTRADA} procesable bajo {resuelto.carpeta_del_mod}/textures"
        )
    return InformeDelPerfil(
        perfil=perfil,
        mod=resuelto.mod,
        n_habilitados=len(resuelto.enabled),
        n_texturas=len(normales),
        hallazgos=tuple(hallazgos),
    )


def diagnostico_como_resultado(
    *,
    mods_dir: pathlib.Path,
    data_root: pathlib.Path,
    perfil: str,
    mod: str,
    maximo_de_hallazgos: int = MAXIMO_DE_HALLAZGOS_EN_EL_RESULTADO,
) -> dict[str, Any]:
    """El diagnóstico como resultado de tool (``success`` + ``message`` canónico + campos estructurados), ACOTADO.

    Es lo que devuelven la GUI (dispatcher) y el agente LLM: las dos superficies llaman a ESTA función con las mismas raíces y el mismo
    perfil, así que no pueden contestar distinto. Síncrona y bloqueante (recorre el overlay): quien la llame desde código async la corre
    en un hilo. Solo un ``PerfilError`` se vuelve resultado (``success: False`` con el motivo en ``message``): cualquier otra excepción
    es un bug o un fallo inesperado y sube a la capa de errores de la superficie.

    ``success`` dice que el diagnóstico CORRIÓ, no que el perfil esté limpio: los tapados van en ``hallazgos`` (recortados a
    ``maximo_de_hallazgos``; ``n_hallazgos`` y ``truncado`` dicen cuántos había). ``impide_medir`` es lo que bloquearía a ``generar``.
    """
    try:
        informe = diagnosticar_perfil(mods_dir=mods_dir, data_root=data_root, perfil=perfil, mod=mod)
    except PerfilError as exc:
        return {"success": False, "message": str(exc), "perfil": perfil, "mod": mod, "alcance": ALCANCE_DEL_DIAGNOSTICO}
    visibles = informe.hallazgos[: max(0, maximo_de_hallazgos)]
    return {
        "success": True,
        "message": "",
        "perfil": informe.perfil,
        "mod": informe.mod,
        "n_habilitados": informe.n_habilitados,
        "n_texturas": informe.n_texturas,
        "n_hallazgos": len(informe.hallazgos),
        "hallazgos": [dataclasses.asdict(h) for h in visibles],
        "truncado": len(visibles) < len(informe.hallazgos),
        "impide_medir": any(h.tipo in TIPOS_QUE_IMPIDEN_MEDIR for h in informe.hallazgos),
        "alcance": ALCANCE_DEL_DIAGNOSTICO,
    }
