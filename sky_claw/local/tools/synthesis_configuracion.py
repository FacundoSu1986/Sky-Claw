"""Identidad de los ajustes que se usaron al publicar un parche de Synthesis."""

from __future__ import annotations

import os
import pathlib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PerfilDeSynthesis:
    """El perfil de MO2, el perfil de Synthesis y el PipelineSettings.json de una corrida."""

    mo2_profile: str
    synthesis_profile: str
    settings_path: pathlib.Path
    ruta_del_constructor: bool = False
    identificador_del_constructor: bool = False


def perfil_para_verificar(mo2_profile: str, publicado: PerfilDeSynthesis | None = None) -> PerfilDeSynthesis | None:
    """Usar la configuración declarada o la última publicación de este perfil en esta sesión.

    Tras un reinicio, una ruta desconocida no se deduce del directorio actual ni de un
    recibo que pudo editar un mod. Sin una fuente comprobable se rechazan los recibos.
    """
    if publicado is not None and publicado.mo2_profile != mo2_profile:
        publicado = None
    ruta = os.environ.get("SYNTHESIS_PIPELINE_SETTINGS")
    if ruta and not (publicado and publicado.ruta_del_constructor):
        settings_path = pathlib.Path(ruta)
    elif publicado is not None:
        settings_path = publicado.settings_path
    else:
        return None
    identificador = os.environ.get("SYNTHESIS_PROFILE_IDENTIFIER")
    if identificador is None or (publicado and publicado.identificador_del_constructor):
        identificador = publicado.synthesis_profile if publicado else mo2_profile
    return PerfilDeSynthesis(
        mo2_profile=mo2_profile,
        synthesis_profile=identificador.strip(),
        settings_path=settings_path,
    )
