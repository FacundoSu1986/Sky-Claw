"""Lo que la ventana le cuenta al usuario mientras Sky-Claw arranca y, si no pudo, por qué y cómo se arregla.

El arranque vive en ``_bootloader._bootstrap``; acá está su estado visible. Sin esto, una falla dejaba la ventana en
«Inicializando contexto…» para siempre: NiceGUI registra la excepción de un handler de arranque y sigue sirviendo.

La causa se decide por el TIPO del error y a la pantalla no llega su texto: está escrito para quien mira el log y puede
traer rutas internas. El detalle completo queda en ese log, y la pantalla dice en qué carpeta está.
"""

from __future__ import annotations

import errno
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import IntEnum
from typing import TYPE_CHECKING

from sky_claw.app.core.cutover_admission import CutoverNoAdmisibleError
from sky_claw.app.core.path_resolver import Mo2NoEncontradoError, VariasInstanciasMo2Error
from sky_claw.local.mo2.vfs_broker import VfsInstanceBusyError

if TYPE_CHECKING:
    import pathlib

    from sky_claw.app.gui.state.reactive_store import ReactiveStore

STORE_KEY_ARRANQUE = "arranque"


class PuertoNoDisponibleError(RuntimeError):
    """El puerto está tomado por otro programa o reservado por Windows.

    Con tipo propio porque ``asyncio`` entrega el segundo caso como un «permiso denegado» sin ruta, igual que un archivo
    bloqueado.
    """


class EtapaDeArranque(IntEnum):
    """Etapas del arranque real, en orden."""

    DATOS = 0
    HERRAMIENTAS = 1
    ASISTENTE = 2


ETAPAS: dict[EtapaDeArranque, str] = {
    EtapaDeArranque.DATOS: "Configuración y datos",
    EtapaDeArranque.HERRAMIENTAS: "Buscando Skyrim, MO2 y tus herramientas",
    EtapaDeArranque.ASISTENTE: "Asistente",
}


@dataclass(frozen=True, slots=True)
class FallaDeArranque:
    """Por qué no abrió, en palabras del usuario.

    Con ``linea``, se arregla agregándola a la configuración y ``que_hacer`` explica qué poner en ella. Sin ``linea``,
    ``que_hacer`` termina presentando la carpeta de los registros.
    """

    causa: str
    que_hacer: str
    linea: str = ""
    config: str = ""
    registros: str = ""

    @property
    def abrir_config(self) -> str:
        """Para «Ejecutar» de Windows: abre la configuración y, si todavía no existe, ofrece crearla."""
        return f'notepad "{self.config}"'

    @property
    def para_copiar(self) -> tuple[tuple[str, str, str], ...]:
        """Por cada botón de copiar: su rótulo, lo que dice después de copiar y el texto que copia."""
        if self.linea:
            return (
                ("Copiar el comando", "Comando copiado", self.abrir_config),
                ("Copiar la línea", "Línea copiada", self.linea),
            )
        return (("Copiar la ruta", "Ruta copiada", self.registros),)


@dataclass(frozen=True, slots=True)
class EstadoDeArranque:
    etapa: EtapaDeArranque = EtapaDeArranque.DATOS
    falla: FallaDeArranque | None = None


# ── Causas ────────────────────────────────────────────────────────────────────

_VOLVER_A_ABRIR = "Cerrá Sky-Claw y volvé a abrirlo. Si pasa de nuevo, el detalle completo está en esta carpeta:"
_CERRAR_EL_OTRO = (
    "Cerralo, esperá unos segundos y volvé a abrir este. Si sigue pasando, reiniciá la PC. "
    "El detalle completo está en esta carpeta:"
)
#: Dos claves iguales también invalidan el archivo.
_SI_YA_HAY_UNA = "Si ya hay una línea que empieza con mo2_root, reemplazala:"

_BASE_OCUPADA = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})


def _codigo_sqlite(exc: BaseException) -> int | None:
    """Código base de SQLite. Los extendidos (``SQLITE_BUSY_RECOVERY``…) son la misma causa para quien la lee."""
    codigo = getattr(exc, "sqlite_errorcode", None) if isinstance(exc, sqlite3.Error) else None
    return None if codigo is None else codigo & 0xFF


def _linea_mo2_root(carpeta: object) -> str:
    r"""Entre tres comillas simples la carpeta se pega como la copia Windows: ni ``\`` ni ``O'Brien`` rompen el TOML."""
    ruta = str(carpeta)
    if "'''" in ruta:  # Cerraría las comillas antes de tiempo: va entre dobles, con las barras escapadas.
        return f"mo2_root = {json.dumps(ruta, ensure_ascii=False)}"
    return f"mo2_root = '''{ruta}'''"


def _mo2_no_encontrado(exc: BaseException) -> FallaDeArranque | None:
    if not isinstance(exc, Mo2NoEncontradoError):
        return None
    return FallaDeArranque(
        causa="No encuentro Mod Organizer 2.",
        que_hacer=f"Poné arriba de todo esta línea, con la carpeta de tu MO2 entre las comillas. {_SI_YA_HAY_UNA}",
        linea=_linea_mo2_root(r"D:\Juegos\MO2"),
    )


def _varias_instancias_de_mo2(exc: BaseException) -> FallaDeArranque | None:
    if not isinstance(exc, VariasInstanciasMo2Error):
        return None
    return FallaDeArranque(
        causa="Hay más de una instancia de Mod Organizer 2 y no sé cuál usar.",
        que_hacer=(
            "Abrí Mod Organizer 2, elegí la instancia que usás, cerralo y volvé a abrir Sky-Claw. "
            "Si sigue igual, poné arriba de todo esta línea y cambiá NOMBRE por el de la instancia que usás "
            f"({', '.join(exc.nombres)}). Así Sky-Claw abre, pero todavía no puede correr herramientas dentro de MO2. "
            f"{_SI_YA_HAY_UNA}"
        ),
        linea=_linea_mo2_root(exc.raiz / "NOMBRE"),
    )


def _mo2_en_uso(exc: BaseException) -> FallaDeArranque | None:
    if not isinstance(exc, VfsInstanceBusyError):
        return None
    return FallaDeArranque("Otro Sky-Claw ya está usando tu Mod Organizer 2.", _CERRAR_EL_OTRO)


def _base_ocupada(exc: BaseException) -> FallaDeArranque | None:
    if _codigo_sqlite(exc) not in _BASE_OCUPADA:
        return None
    return FallaDeArranque("Otro programa está usando la base de datos de Sky-Claw.", _VOLVER_A_ABRIR)


def _puerto_ocupado(exc: BaseException) -> FallaDeArranque | None:
    if not isinstance(exc, PuertoNoDisponibleError):
        return None
    return FallaDeArranque(
        "Otro programa está usando un puerto que Sky-Claw necesita.",
        f"Casi siempre es otro Sky-Claw que quedó abierto. {_CERRAR_EL_OTRO}",
    )


def _sin_espacio(exc: BaseException) -> FallaDeArranque | None:
    if _codigo_sqlite(exc) != sqlite3.SQLITE_FULL and getattr(exc, "errno", None) != errno.ENOSPC:
        return None
    return FallaDeArranque(
        "No queda espacio en el disco.",
        "Liberá espacio y volvé a abrir Sky-Claw. El detalle completo está en esta carpeta:",
    )


def _sin_permiso(exc: BaseException) -> FallaDeArranque | None:
    if not isinstance(exc, PermissionError):
        return None
    archivo = f"este archivo: {exc.filename}" if exc.filename else "un archivo que Sky-Claw necesita."
    return FallaDeArranque(
        f"El sistema no dejó abrir {archivo}",
        f"Puede estar abierto en otro programa o bloqueado por el antivirus. {_VOLVER_A_ABRIR}",
    )


def _datos_sin_cerrar(exc: BaseException) -> FallaDeArranque | None:
    if not isinstance(exc, CutoverNoAdmisibleError):
        return None
    return FallaDeArranque(
        "Quedaron datos de una versión anterior sin cerrar, y Sky-Claw no abre para no dañarlos.",
        "No borres nada. El detalle, con el archivo que hay que revisar, está en esta carpeta:",
    )


#: Se prueban en orden sobre cada eslabón de la cadena ``raise … from``.
_CAUSAS: tuple[Callable[[BaseException], FallaDeArranque | None], ...] = (
    _mo2_no_encontrado,
    _varias_instancias_de_mo2,
    _mo2_en_uso,
    _puerto_ocupado,
    _datos_sin_cerrar,
    _base_ocupada,
    _sin_espacio,
    _sin_permiso,
)


def describir_falla(exc: BaseException, *, config: pathlib.PurePath, registros: pathlib.PurePath) -> FallaDeArranque:
    """La primera causa conocida de la cadena de ``exc``; si no hay ninguna, el tipo del error y cómo seguir."""
    falla = FallaDeArranque(f"Algo falló mientras se abría ({type(exc).__name__}).", _VOLVER_A_ABRIR)
    # Solo ``__cause__``: ``__context__`` trae errores que el código ya había atendido.
    eslabon: BaseException | None = exc
    while eslabon is not None:
        conocida = next((f for causa in _CAUSAS if (f := causa(eslabon)) is not None), None)
        if conocida is not None:
            falla = conocida
            break
        eslabon = eslabon.__cause__
    return replace(falla, config=str(config), registros=str(registros))


# ── Estado publicado ──────────────────────────────────────────────────────────


def estado_del_arranque(store: ReactiveStore) -> EstadoDeArranque:
    return store.get(STORE_KEY_ARRANQUE) or EstadoDeArranque()


def publicar_etapa(store: ReactiveStore, etapa: EtapaDeArranque) -> None:
    store.set(STORE_KEY_ARRANQUE, EstadoDeArranque(etapa))


def publicar_falla(
    store: ReactiveStore, exc: BaseException, *, config: pathlib.PurePath, registros: pathlib.PurePath
) -> None:
    falla = describir_falla(exc, config=config, registros=registros)
    store.set(STORE_KEY_ARRANQUE, replace(estado_del_arranque(store), falla=falla))
