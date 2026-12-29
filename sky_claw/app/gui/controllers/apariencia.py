"""Preferencia visual de la interfaz, independiente de proveedores y aprobaciones."""

from __future__ import annotations

import logging
from pathlib import Path

from sky_claw.app.gui.state import ReactiveStore
from sky_claw.local.local_config import persistir_campo_bloqueante

logger = logging.getLogger(__name__)

CLAVE_TEMA = "tema_gui"
PREDETERMINADO = "forja"
HIELO = "hielo_fuego"
ENTERPRISE = "enterprise"
TEMAS = {PREDETERMINADO: "Forja", HIELO: "Hielo y fuego", ENTERPRISE: "Enterprise"}


def tema_vigente(valor: object) -> str:
    """Los perfiles antiguos y los valores desconocidos conservan la Forja original."""
    return valor if isinstance(valor, str) and valor in TEMAS else PREDETERMINADO


async def guardar_tema(ruta: Path, tema: object, store: ReactiveStore) -> str | None:
    """Publica el cambio sólo después de persistirlo, sin recargar el resto de Ajustes."""
    if not isinstance(tema, str) or tema not in TEMAS:
        return "La apariencia elegida no es válida."
    # La GUI usa Config (TOML). El escritor de un .json legacy descartaría este campo.
    if ruta.suffix.lower() == ".json":
        return "La apariencia necesita el perfil TOML de Sky-Claw."
    try:
        await persistir_campo_bloqueante(ruta, CLAVE_TEMA, tema)
    except Exception:
        logger.exception("No se pudo guardar la apariencia en %s", ruta)
        return "No se pudo guardar la apariencia. Se conserva el tema anterior."
    store.set(CLAVE_TEMA, tema)
    return None
