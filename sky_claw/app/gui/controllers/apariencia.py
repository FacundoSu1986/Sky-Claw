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

# El color es independiente del tema. Volver a Forja no borra esta preferencia.
CLAVE_MODO_ENTERPRISE = "modo_enterprise"
OSCURO = "oscuro"
CLARO = "claro"
MODOS_ENTERPRISE = {OSCURO: "Oscuro", CLARO: "Claro"}


def tema_vigente(valor: object) -> str:
    """Los perfiles antiguos y los valores desconocidos conservan la Forja original."""
    return valor if isinstance(valor, str) and valor in TEMAS else PREDETERMINADO


def modo_enterprise_vigente(valor: object) -> str:
    return valor if isinstance(valor, str) and valor in MODOS_ENTERPRISE else OSCURO


async def guardar_tema(ruta: Path, tema: object, store: ReactiveStore) -> str | None:
    if not isinstance(tema, str) or tema not in TEMAS:
        return "La apariencia elegida no es válida."
    return await _guardar_preferencia(ruta, CLAVE_TEMA, tema, store)


async def guardar_modo_enterprise(ruta: Path, modo: object, store: ReactiveStore) -> str | None:
    if not isinstance(modo, str) or modo not in MODOS_ENTERPRISE:
        return "El modo de Enterprise elegido no es válido."
    return await _guardar_preferencia(ruta, CLAVE_MODO_ENTERPRISE, modo, store)


async def _guardar_preferencia(ruta: Path, clave: str, valor: str, store: ReactiveStore) -> str | None:
    """Publica el cambio sólo después de persistirlo, sin recargar el resto de Ajustes."""
    # La GUI usa Config (TOML). El escritor de un .json legacy descartaría este campo.
    if ruta.suffix.lower() == ".json":
        return "La apariencia necesita el perfil TOML de Sky-Claw."
    try:
        await persistir_campo_bloqueante(ruta, clave, valor)
    except Exception:
        logger.exception("No se pudo guardar la apariencia en %s", ruta)
        return "No se pudo guardar la apariencia. Se conserva la selección anterior."
    store.set(clave, valor)
    return None
