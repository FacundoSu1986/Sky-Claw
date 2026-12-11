"""BodySlide PR 4a — el preset que eligió el operador, uno por grupo (D-H, D-I).

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3.

El estilo de cuerpo es una decisión de gusto del operador, no un dato que Sky-Claw pueda deducir. La
elección se guarda en la config como un mapa ``{grupo: preset}`` y este módulo es su único dueño:

- **Guardar** cambia UNA entrada, releyendo el mapa del disco bajo el lock de escritura compartido.
  El merge-on-save de ``Config.save()`` compara por clave de primer nivel: reasignar el mapa que una
  instancia vieja tiene en memoria borraría en silencio los grupos que otra superficie guardó. La GUI
  y el agente guardan por la misma función; ``tests/test_bodyslide_presets_guardados.py`` congela por
  AST quién conoce el nombre del campo.
- **Resolver** el preset de una corrida es :func:`resolver_preset`, que llama solo
  ``BodySlidePipelineService`` (censo en ``tests/test_bodyslide_servicio_publicacion.py``).
"""

from __future__ import annotations

import pathlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sky_claw.local.local_config import (
    _obtener_lock_de_escritura,
    abrir_config_para_persistir,
    escribir_campo,
    guardar_config,
)
from sky_claw.local.tools.bodyslide_headless import (
    HeadlessContractError,
    validar_nombre_de_grupo,
    validar_nombre_de_preset,
)
from sky_claw.local.tools.synthesis_shim import hilo_hasta_terminar

#: Nombre del campo en la config. Solo este módulo y los defaults de ``Config`` lo nombran.
CAMPO_DE_PRESETS = "bodyslide_presets"


class PresetsIlegiblesError(ValueError):
    """El valor guardado no es un mapa ``{texto: texto}``: no se interpreta ni se sobrescribe."""


class PresetNoGuardableError(ValueError):
    """El grupo o el preset no cumplen el contrato de nombres del runner: no se guarda."""


def presets_de(config: Any) -> dict[str, str]:
    """Devuelve el mapa ``{grupo: preset}`` de ``config`` (vacío si no hay elección guardada).

    Raises:
        PresetsIlegiblesError: el campo existe pero no es un mapa de textos a textos.
    """
    valor = getattr(config, CAMPO_DE_PRESETS, None)
    if valor is None:
        return {}
    if not isinstance(valor, Mapping) or not all(
        isinstance(grupo, str) and isinstance(preset, str) for grupo, preset in valor.items()
    ):
        raise PresetsIlegiblesError(f"'{CAMPO_DE_PRESETS}' en la config no es un mapa de grupo a preset")
    return dict(valor)


def leer_presets(path: pathlib.Path) -> dict[str, str]:
    """Lee el mapa desde el disco. Bloqueante (I/O): llamar desde un hilo en contexto async.

    Un archivo ilegible propaga el error del parser (fail-closed, como ``abrir_config_para_persistir``).
    """
    return presets_de(abrir_config_para_persistir(path))


def validar_par_guardable(grupo: str, preset: str) -> None:
    """Valida grupo y preset con el contrato de nombres del runner, antes de pedir aprobación.

    Raises:
        PresetNoGuardableError: alguno de los dos nunca podría llegar a ``-g``/``-p``.
    """
    try:
        validar_nombre_de_grupo(grupo)
        validar_nombre_de_preset(preset)
    except HeadlessContractError as exc:
        raise PresetNoGuardableError(str(exc)) from exc


def guardar_preset_de_grupo(path: pathlib.Path, grupo: str, preset: str) -> None:
    """Guarda ``preset`` como la elección de ``grupo``, sin tocar las de otros grupos.

    Relee el mapa del disco, cambia solo la entrada de ``grupo`` y reasigna la clave entera (una
    mutación en el lugar no avanza la generación y no se persistiría). Bloqueante: desde código async,
    usar :func:`guardar_preset_de_grupo_bloqueante`, que además serializa con el lock de escritura.

    Raises:
        PresetNoGuardableError: el grupo o el preset no cumplen el contrato de nombres del runner.
        PresetsIlegiblesError: el mapa guardado no se puede interpretar; no se sobrescribe.
    """
    validar_par_guardable(grupo, preset)
    config = abrir_config_para_persistir(path)
    mapa = presets_de(config)
    mapa[grupo] = preset
    escribir_campo(config, CAMPO_DE_PRESETS, mapa)
    guardar_config(config, path)


async def guardar_preset_de_grupo_bloqueante(path: pathlib.Path, grupo: str, preset: str) -> None:
    """Envoltorio async de :func:`guardar_preset_de_grupo` bajo el lock de escritura compartido.

    Es el mismo lock de ``persistir_campo_bloqueante`` y ``guardar_config_bloqueante``: la relectura y
    la escritura forman un solo ciclo, así dos guardados concurrentes no se pisan. Un hilo no se cancela:
    si cancelan al llamador, el lock se sostiene hasta que el hilo termina (``hilo_hasta_terminar``), porque
    soltarlo antes dejaría a otro guardado releer el mapa viejo y borrar este grupo al escribir.
    """
    validar_par_guardable(grupo, preset)
    async with _obtener_lock_de_escritura():
        await hilo_hasta_terminar(guardar_preset_de_grupo, path, grupo, preset)


@dataclass(frozen=True, slots=True)
class PresetResuelto:
    """El preset con el que corre BodySlide, o el motivo por el que no se lanza."""

    preset: str | None
    motivo: str = ""


def resolver_preset(guardados: Mapping[str, str], grupo: str, pedido: str | None) -> PresetResuelto:
    """D-I: el preset de la corrida es el que el operador eligió para el grupo.

    - Sin preset pedido, se usa el guardado; sin guardado, no se construye.
    - Un preset pedido solo vale si coincide con el guardado: que el catálogo lo verifique prueba que
      existe, no que el operador lo eligió. Cambiar la elección es una escritura confirmada.
    """
    guardado = guardados.get(grupo)
    if guardado is None:
        return PresetResuelto(
            preset=None,
            motivo=(
                f"BodySlide no se lanzó: el operador todavía no eligió un preset para el grupo '{grupo}'. "
                "Preguntale cuál quiere y guardalo con save_bodyslide_preset; no elijas uno por tu cuenta."
            ),
        )
    if pedido is not None and pedido != guardado:
        return PresetResuelto(
            preset=None,
            motivo=(
                f"BodySlide no se lanzó: el preset {pedido!r} no es el que el operador eligió para el grupo "
                f"'{grupo}' ({guardado!r}). Para cambiarlo, confirmalo con el operador y guardalo con "
                "save_bodyslide_preset."
            ),
        )
    return PresetResuelto(preset=guardado)


# ---------------------------------------------------------------------------
# PR 4c-1 (D-N3): ganador de cada choque de salida, por (grupo, clave)
# ---------------------------------------------------------------------------

#: Campo ``{grupo: {clave: outfit}}``. La clave es la de upstream en minúsculas (D-N2).
CAMPO_DE_GANADORES = "bodyslide_ganadores"


class GanadoresIlegiblesError(ValueError):
    """El valor guardado no es un mapa ``{texto: {texto: texto}}``: no se interpreta ni se sobrescribe."""


class GanadorNoGuardableError(ValueError):
    """Grupo, clave u outfit vacíos o con caracteres de control: no se guardan."""


def ganadores_de(config: Any) -> dict[str, dict[str, str]]:
    """Devuelve ``{grupo: {clave: outfit}}`` de ``config`` (vacío si no hay ganadores guardados).

    Raises:
        GanadoresIlegiblesError: el campo existe pero no tiene la forma esperada.
    """
    valor = getattr(config, CAMPO_DE_GANADORES, None)
    if valor is None:
        return {}
    if not isinstance(valor, Mapping) or not all(
        isinstance(grupo, str)
        and isinstance(por_clave, Mapping)
        and all(isinstance(c, str) and isinstance(o, str) for c, o in por_clave.items())
        for grupo, por_clave in valor.items()
    ):
        raise GanadoresIlegiblesError(f"'{CAMPO_DE_GANADORES}' en la config no es un mapa de grupo a ganadores")
    return {grupo: dict(por_clave) for grupo, por_clave in valor.items()}


def leer_ganadores(path: pathlib.Path) -> dict[str, dict[str, str]]:
    """Lee el mapa desde el disco. Bloqueante (I/O). Un archivo ilegible propaga el error (fail-closed)."""
    return ganadores_de(abrir_config_para_persistir(path))


def _validar_ganador(grupo: str, clave: str, outfit: str) -> None:
    for nombre, valor in (("grupo", grupo), ("clave", clave), ("outfit", outfit)):
        if not valor or any(ord(c) < 32 for c in valor):
            raise GanadorNoGuardableError(f"{nombre} vacío o con caracteres de control: {valor!r}")


def guardar_ganador_de_clave(path: pathlib.Path, grupo: str, clave: str, outfit: str) -> None:
    """Guarda ``outfit`` como ganador de ``clave`` en ``grupo``, sin tocar otras entradas.

    Relee el mapa del disco, cambia solo ``[grupo][clave.lower()]`` y reasigna el campo entero.
    Bloqueante: desde código async, usar :func:`guardar_ganador_de_clave_bloqueante`.

    Raises:
        GanadorNoGuardableError: algún valor vacío o con caracteres de control.
        GanadoresIlegiblesError: el mapa guardado no se puede interpretar; no se sobrescribe.
    """
    _validar_ganador(grupo, clave, outfit)
    config = abrir_config_para_persistir(path)
    mapa = ganadores_de(config)
    mapa[grupo] = {**mapa.get(grupo, {}), clave.lower(): outfit}
    escribir_campo(config, CAMPO_DE_GANADORES, mapa)
    guardar_config(config, path)


async def guardar_ganador_de_clave_bloqueante(path: pathlib.Path, grupo: str, clave: str, outfit: str) -> None:
    """Envoltorio async bajo el lock de escritura compartido (misma receta que los presets)."""
    _validar_ganador(grupo, clave, outfit)
    async with _obtener_lock_de_escritura():
        await hilo_hasta_terminar(guardar_ganador_de_clave, path, grupo, clave, outfit)


__all__ = [
    "CAMPO_DE_GANADORES",
    "CAMPO_DE_PRESETS",
    "GanadorNoGuardableError",
    "GanadoresIlegiblesError",
    "PresetNoGuardableError",
    "PresetResuelto",
    "PresetsIlegiblesError",
    "ganadores_de",
    "guardar_ganador_de_clave",
    "guardar_ganador_de_clave_bloqueante",
    "guardar_preset_de_grupo",
    "guardar_preset_de_grupo_bloqueante",
    "leer_ganadores",
    "leer_presets",
    "presets_de",
    "resolver_preset",
    "validar_par_guardable",
]
