"""El SQLite que viaja en ``SkyClawApp.exe``, fijado por huella (H-7).

El Python 3.11.9 con el que se congela la app es el último 3.11 con instalador para Windows y trae SQLite 3.45.1. Las
versiones 3.7.0 a 3.51.2 tienen la falla «WAL-reset»: dos conexiones que escriben o hacen checkpoint de la misma base
en modo WAL en el mismo instante pueden corromperla (https://sqlite.org/wal.html). Sky-Claw usa WAL con varias
conexiones y varios procesos.

La DLL sale del paquete oficial de Python en NuGet: es del mismo origen que la de 3.11.9 y exporta las 87 funciones que
importa su ``_sqlite3.pyd``. Se toma la de 3.15 porque 3.12, 3.13 y 3.14 todavía traen versiones con la falla.

``sky_claw.spec`` llama a :func:`fijar_sqlite`, así que todo camino que congela la app la cambia; ``reconciliar_sbom``
compara la huella de la que quedó dentro del ``.exe`` y bloquea el build si es otra. Para subir la versión se cambian
juntas las cinco constantes de abajo.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import os
import time
import urllib.request
import zipfile
from collections.abc import Sequence
from pathlib import Path

VERSION = "3.53.4"
URL_PAQUETE = "https://api.nuget.org/v3-flatcontainer/python/3.15.3/python.3.15.3.nupkg"
SHA256_PAQUETE = "eab0df8436d8edef599d8fabdc24364698441c26e066aa8428d29dba0c6de7b4"
MIEMBRO = "tools/DLLs/sqlite3.dll"
SHA256_DLL = "2315ad5697237a82f2ff20be34325b09cbbb9b5d6d48c87105c859b8b6a80300"

NOMBRE_DLL = "sqlite3.dll"
_INTENTOS = 3
_ESPERA_ENTRE_INTENTOS_S = 2.0

#: Entrada del TOC de PyInstaller: ``(destino, origen, tipo)``.
EntradaToc = tuple[str, str, str]


class SqliteFijadoError(RuntimeError):
    """No se pudo dejar en el bundle el SQLite fijado: el build se corta."""


def _descargar(url: str) -> bytes:
    # La URL es una constante https de este módulo y lo descargado se compara con su huella antes de usarlo.
    with urllib.request.urlopen(url, timeout=60) as respuesta:  # noqa: S310  # nosec B310
        datos: bytes = respuesta.read()
    return datos


def _descargar_con_reintentos(url: str) -> bytes:
    for intento in range(1, _INTENTOS + 1):
        try:
            return _descargar(url)
        except (OSError, http.client.HTTPException) as exc:
            if intento == _INTENTOS:
                raise SqliteFijadoError(
                    f"No se pudo descargar SQLite {VERSION} de {url} en {_INTENTOS} intentos: {exc}. "
                    "Construir el .exe necesita internet: revisá la conexión y volvé a probar."
                ) from exc
            time.sleep(_ESPERA_ENTRE_INTENTOS_S)
    raise AssertionError("inalcanzable")


def _exigir_huella(datos: bytes, esperada: str, que: str) -> None:
    obtenida = hashlib.sha256(datos).hexdigest()
    if obtenida != esperada:
        raise SqliteFijadoError(f"La huella {que} no es la fijada: se esperaba {esperada} y es {obtenida}.")


def obtener_dll(destino: Path) -> Path:
    """Deja en ``destino`` la DLL fijada y devuelve su ruta; solo la descarga si no está ya, con su huella exacta."""
    dll = destino / NOMBRE_DLL
    if dll.is_file() and hashlib.sha256(dll.read_bytes()).hexdigest() == SHA256_DLL:
        return dll

    paquete = _descargar_con_reintentos(URL_PAQUETE)
    _exigir_huella(paquete, SHA256_PAQUETE, "del paquete descargado")
    with zipfile.ZipFile(io.BytesIO(paquete)) as zf:
        datos = zf.read(MIEMBRO)
    _exigir_huella(datos, SHA256_DLL, f"de {NOMBRE_DLL} dentro del paquete")

    destino.mkdir(parents=True, exist_ok=True)
    temporal = dll.with_suffix(".tmp")
    temporal.write_bytes(datos)
    os.replace(temporal, dll)
    return dll


def fijar_sqlite(binarios: Sequence[EntradaToc], trabajo: str | Path) -> list[EntradaToc]:
    """Devuelve ``Analysis.binaries`` con la DLL de SQLite cambiada por la fijada; el resto queda igual."""
    cambiar = [i for i, (dest, _, _) in enumerate(binarios) if Path(dest).name.casefold() == NOMBRE_DLL]
    if len(cambiar) != 1:
        raise SqliteFijadoError(
            f"Se esperaba un solo {NOMBRE_DLL} en el bundle y hay {len(cambiar)}: este Python arma SQLite de otra "
            "forma y no se puede asegurar qué versión usaría el .exe."
        )
    dll = obtener_dll(Path(trabajo) / "sqlite_fijado")
    nuevos = list(binarios)
    destino, _, tipo = nuevos[cambiar[0]]
    nuevos[cambiar[0]] = (destino, str(dll), tipo)
    return nuevos
