"""Rutas de las bases que se derivan de ``--db-path``.

Módulo aparte y solo con la biblioteca estándar: ``stage6_mode`` valida estas rutas antes de cargar ``Config``, y
tiene que validar exactamente las mismas que después abre ``AppContext``.
"""

from __future__ import annotations

import os
import pathlib

#: Todas las bases que se derivan de ``--db-path``: historial del chat y vault de credenciales.
SUFIJOS_DERIVADOS = ("_history", "_vault")


def ruta_derivada_de_db(db_path: str | os.PathLike[str], sufijo: str) -> pathlib.Path:
    """Ruta de una base hermana de ``--db-path`` (ver :data:`SUFIJOS_DERIVADOS`).

    Solo cambia el NOMBRE del archivo y la deja en el mismo directorio:
    ``datos/mod_registry.db`` -> ``datos/mod_registry_history.db`` (el mismo
    archivo de siempre). Antes se hacía ``str(db_path).replace(".db", ...)``,
    que también reescribía directorios con ".db" en el nombre y, si el archivo
    no terminaba en ".db", devolvía la MISMA base del registro.
    """
    base = pathlib.Path(db_path)
    return base.with_name(f"{base.stem}{sufijo}{base.suffix}")
