"""Diff de activación/contigüidad de la salida administrada de Synthesis, en SOLO LECTURA (PR-2b3).

ADR 0019 §2.3: mientras el perfil de MO2 no sea quiescente (hasta PR-5), ``modlist.txt`` y
``plugins.txt`` se conservan byte a byte. Este módulo solo LEE los dos archivos del perfil y dice qué
habría que cambiar para que la corrida tenga efecto: habilitar ``+Sky-Claw Synthesis Output``, activar
cada salida y dejar los splits de cada grupo (``<Grupo>.esp``, ``<Grupo>_2.esp``…) adyacentes,
ordenados y antes de los plugins de LOD. La activación transaccional es de PR-5.

El ancla ``test_el_modulo_no_contiene_primitivas_de_escritura`` congela que acá no haya ninguna
primitiva de escritura.
"""

from __future__ import annotations

import pathlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sky_claw.local.loot.outcome import parse_load_order_bytes
from sky_claw.local.mo2.ganadores import _coincidencias_de_mod
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes
from sky_claw.local.tools.output_targets import SYNTHESIS_MANAGED_MOD_NAME
from sky_claw.local.tools.stage_readiness import capturar_perfil
from sky_claw.local.tools.synthesis_runner import es_output_de_grupo

#: Plugins de LOD que deben cargar DESPUÉS de las salidas de Synthesis (ADR 0019 §2.3).
PLUGINS_DE_LOD: frozenset[str] = frozenset({"dyndolod.esm", "dyndolod.esp", "occlusion.esp"})

_SPLIT = re.compile(r"(?P<grupo>.+)_(?P<n>[2-9]|[1-9][0-9]+)")


class DiffDeActivacionError(RuntimeError):
    """El perfil no se pudo leer o es ambiguo: el diff no se puede afirmar (falla cerrado)."""


@dataclass(frozen=True, slots=True)
class DiffDeActivacion:
    """Lo que falta para activar la salida administrada. ``aplicado`` es siempre ``False`` hasta PR-5."""

    estado_del_mod: str  # "habilitado" | "deshabilitado" | "ausente"
    plugins_ausentes: tuple[str, ...]
    plugins_inactivos: tuple[str, ...]
    grupos_no_contiguos: tuple[str, ...]
    despues_de_lod: tuple[str, ...]
    cambios_requeridos: tuple[str, ...]
    splits_obsoletos: tuple[str, ...] = ()
    orden_de_grupos_incorrecto: bool = False
    orden_esperado: tuple[str, ...] = ()
    aplicado: bool = False
    activos: tuple[str, ...] = ()  # sólo para verificar el perfil, no se publica el load order

    def to_dict(self) -> dict[str, Any]:
        return {
            "mod": SYNTHESIS_MANAGED_MOD_NAME if self.estado_del_mod != "no_aplica" else None,
            "estado_del_mod": self.estado_del_mod,
            "plugins_ausentes": list(self.plugins_ausentes),
            "plugins_inactivos": list(self.plugins_inactivos),
            "grupos_no_contiguos": list(self.grupos_no_contiguos),
            "despues_de_lod": list(self.despues_de_lod),
            "cambios_requeridos": list(self.cambios_requeridos),
            "splits_obsoletos": list(self.splits_obsoletos),
            "orden_de_grupos_incorrecto": self.orden_de_grupos_incorrecto,
            "orden_esperado": list(self.orden_esperado),
            "aplicado": self.aplicado,
        }


def _estado_del_mod(modlist: bytes) -> str:
    """Usa la misma captura y semántica de MO2 que el verificador del ESP ganador."""
    try:
        habilitados = parsear_modlist_bytes(modlist)
    except VfsAttestationError as exc:
        raise DiffDeActivacionError(str(exc)) from exc
    deshabilitados = [
        linea.strip()[1:].strip() for linea in modlist.decode("utf-8-sig").splitlines() if linea.strip().startswith("-")
    ]
    positivos = _coincidencias_de_mod(habilitados, SYNTHESIS_MANAGED_MOD_NAME)
    negativos = _coincidencias_de_mod(deshabilitados, SYNTHESIS_MANAGED_MOD_NAME)
    if len(positivos) + len(negativos) > 1:
        raise DiffDeActivacionError("modlist.txt repite el mod de salida de Synthesis")
    if positivos:
        return "habilitado"
    return "deshabilitado" if negativos else "ausente"


def agrupar_salidas(salidas: Sequence[str]) -> dict[str, list[tuple[int, str]]]:
    """Agrupa las salidas por grupo, cada una con su número de split (1 para ``<Grupo>.esp``).

    ``<X>_<N>.esp`` es split de ``X`` solo si ``N >= 2`` y ``<X>.esp`` también es salida de la corrida;
    si no, es la salida propia de un grupo cuyo nombre termina en número.
    """
    stems = {pathlib.PurePath(s).stem.lower(): pathlib.PurePath(s).stem for s in salidas}
    grupos: dict[str, list[tuple[int, str]]] = {}
    for nombre in salidas:
        stem = pathlib.PurePath(nombre).stem
        coincidencia = _SPLIT.fullmatch(stem)
        if coincidencia and coincidencia["grupo"].lower() in stems:
            if len(coincidencia["n"]) > 255:
                raise DiffDeActivacionError(f"Número de split inválido para {nombre!r}")
            base = stems[coincidencia["grupo"].lower()]
            grupos.setdefault(base, []).append((int(coincidencia["n"]), nombre))
        else:
            grupos.setdefault(stem, []).append((1, nombre))
    return grupos


def splits_ajenos_al_lote(activos: Sequence[str], salidas: Sequence[str]) -> tuple[str, ...]:
    """Sólo cuentan las familias regeneradas. Una corrida parcial no retira grupos ajenos."""
    esperados = {nombre.lower() for nombre in salidas}
    grupos = agrupar_salidas(salidas)
    return tuple(
        nombre
        for nombre in activos
        if nombre.lower() not in esperados and any(es_output_de_grupo(nombre, grupo) for grupo in grupos)
    )


def calcular_diff_de_activacion(*, perfil: pathlib.Path, salidas: Sequence[str]) -> DiffDeActivacion:
    """Compara el perfil de MO2 con las *salidas* (nombres de plugin) de la corrida, sin tocar nada.

    Raises:
        DiffDeActivacionError: ``modlist.txt`` o ``plugins.txt`` ilegibles, un ``modlist.txt``
            malformado o ambiguo, o un ``plugins.txt`` con un plugin repetido.
    """
    try:
        captura = capturar_perfil(perfil)
    except OSError as exc:
        raise DiffDeActivacionError(f"no se pudo leer modlist.txt o plugins.txt: {exc}") from exc
    return calcular_diff_de_captura(captura=captura, salidas=salidas, administrada=True)


def calcular_diff_de_captura(
    *, captura: dict[str, bytes | None], salidas: Sequence[str], administrada: bool
) -> DiffDeActivacion:
    """Calcula lo pendiente sobre los mismos bytes con los que se acreditarán los ganadores."""
    modlist, plugins = captura["modlist.txt"], captura["plugins.txt"]
    if modlist is None or plugins is None:
        raise DiffDeActivacionError("Falta modlist.txt o plugins.txt en el perfil")
    # Una contradicción entre entradas del mod invalida la captura incluso si
    # esta corrida promovió un clon a overwrite o el destino aún no se conoce.
    estado = _estado_del_mod(modlist)
    if not administrada:
        estado = "no_aplica"
    try:
        plugins.decode("utf-8-sig")
    except UnicodeError as exc:
        raise DiffDeActivacionError("plugins.txt no es UTF-8 válido") from exc
    orden: dict[str, int] = {}
    activos: dict[str, str] = {}
    for indice, (entrada, activo) in enumerate(parse_load_order_bytes(plugins.removeprefix(b"\xef\xbb\xbf"))):
        nombre = entrada.decode("utf-8").strip()
        clave = nombre.lower()
        if clave in orden:
            # Mismo criterio que `read_enabled_mods` con el modlist: un load order repetido no tiene
            # posición ni estado afirmables, así que el diff falla cerrado en vez de elegir una línea.
            raise DiffDeActivacionError(f"plugins.txt repite el plugin {nombre!r}: el load order es ambiguo")
        orden[clave] = indice
        if activo:
            activos[clave] = nombre

    # La secuencia del runner lleva el orden declarado en PipelineSettings.json.
    lote = tuple(dict.fromkeys(pathlib.PurePath(s).name for s in salidas))
    grupos = agrupar_salidas(lote)
    nombres = tuple(nombre for miembros in grupos.values() for _, nombre in sorted(miembros))
    obsoletos = splits_ajenos_al_lote(tuple(activos.values()), lote)
    ausentes = tuple(n for n in nombres if n.lower() not in orden)
    inactivos = tuple(n for n in nombres if n.lower() in orden and n.lower() not in activos)

    no_contiguos: list[str] = []
    ultimo = -1
    invertidos = False
    for base, miembros in grupos.items():
        posiciones = [orden.get(nombre.lower()) for _, nombre in sorted(miembros)]
        indices = [i for i in posiciones if i is not None]
        if indices:
            invertidos |= min(indices) < ultimo
            ultimo = max(ultimo, max(indices))
        if len(indices) != len(posiciones):
            continue  # ya informado como ausente; la contigüidad se evalúa con el grupo completo
        if any(b != a + 1 for a, b in zip(indices, indices[1:], strict=False)):
            no_contiguos.append(base)

    primer_lod = min((i for clave, i in orden.items() if clave in PLUGINS_DE_LOD), default=None)
    despues_de_lod = tuple(
        n for n in nombres if primer_lod is not None and n.lower() in orden and orden[n.lower()] > primer_lod
    )

    cambios: list[str] = []
    if administrada and estado != "habilitado":
        cambios.append(f"Habilitar '+{SYNTHESIS_MANAGED_MOD_NAME}' en modlist.txt (hoy: {estado}).")
    cambios.extend(f"Agregar y activar {n} en plugins.txt antes de los plugins de LOD." for n in ausentes)
    cambios.extend(f"Activar {n} en plugins.txt." for n in inactivos)
    cambios.extend(f"Desactivar el split obsoleto {n} en plugins.txt." for n in obsoletos)
    if invertidos:
        cambios.append("Ordenar los grupos en plugins.txt según PipelineSettings.json: " + ", ".join(grupos))
    cambios.extend(f"Dejar adyacentes y ordenados los splits de {g} en plugins.txt." for g in sorted(no_contiguos))
    cambios.extend(f"Mover {n} antes de los plugins de LOD (DynDOLOD/Occlusion)." for n in despues_de_lod)

    return DiffDeActivacion(
        estado_del_mod=estado,
        activos=tuple(activos.values()),
        plugins_ausentes=ausentes,
        plugins_inactivos=inactivos,
        grupos_no_contiguos=tuple(sorted(no_contiguos)),
        splits_obsoletos=obsoletos,
        orden_de_grupos_incorrecto=invertidos,
        orden_esperado=nombres,
        despues_de_lod=despues_de_lod,
        cambios_requeridos=tuple(cambios),
    )


def resultado_de_publicacion(resultado: dict[str, Any], activacion: dict[str, Any]) -> dict[str, Any]:
    """Separar el éxito del generador del veredicto de la etapa en las dos superficies."""
    cambios = activacion.get("cambios_requeridos")
    listo = activacion.get("disponible") is True and activacion.get("perfil_listo") is True and cambios == []
    salida = {**resultado, "activacion": activacion, "build_success": True, "perfil_listo": listo}
    if listo:
        return salida
    detalle = str(activacion.get("motivo") or "No se pudo comprobar la activación del parche en MO2.")
    if isinstance(cambios, list) and cambios:
        detalle = " ".join(str(c) for c in cambios[:3])
        if len(cambios) > 3:
            detalle += f" Quedan {len(cambios) - 3} cambios más en el detalle de activación."
    return {
        **salida,
        "success": False,
        "pendiente": True,
        "reason": "Stage7ActivacionPendiente",
        "message": f"Synthesis generó el parche. Falta confirmar la activación en MO2. {detalle}",
    }


__all__ = [
    "DiffDeActivacion",
    "DiffDeActivacionError",
    "calcular_diff_de_activacion",
    "calcular_diff_de_captura",
    "resultado_de_publicacion",
]
