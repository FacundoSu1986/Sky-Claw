"""Journal durable de la config de BodySlide y su recuperación fail-closed (BodySlide PR 2b).

Diseño: ``docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md`` — D5, y §13 (P-4, C1),
que prevalece sobre D5 donde difieren.

**La propiedad, enunciada sobre el mecanismo:** *la configuración del usuario sólo se
reescribe cuando el journal prueba que el contenido actual es nuestro y que nadie más
puede estar escribiéndolo*. Todo lo que no se puede probar es ``HOLD`` y se preserva:
el archivo, el journal y los temporales ajenos quedan como estaban.

Qué hace falta probar para escribir (cada uno es un veredicto distinto si falta):

1. **Journal íntegro** — schema v1 cerrado (un campo de más o de menos es corrupto),
   checksum propio, nombre de archivo = instancia, sin enlaces ni segundo enlace duro.
2. **Identidad** — misma máquina (``MachineGuid``, lectura de solo lectura del
   registro; con el perfil aislado no se lee y la identidad es desconocida) y misma
   instancia (carpeta de BodySlide identificada por ruta + volumen + índice físico).
3. **Sin cuarentena** del recurso (marcador que escribe PR 2c, C3).
4. **Dueño muerto** — pid + hora de creación del proceso que abrió el journal. Vivo:
   la mutación puede estar en vuelo. Indeterminado: terminalidad desconocida.
5. **Terminalidad** — ``LANZADO`` se escribe ANTES de pedir el spawn; un journal que
   no llegó a ``LANZADO`` prueba que su dueño nunca lo pidió. ``LANZADO`` sin
   ``TERMINAL`` es ``HOLD``: el reinicio de la máquina (``arranque_del_sistema``) se
   registra como dato y **por sí solo no autoriza** (P-4).
6. **Bytes** — cada archivo se clasifica ANTES de escribir nada: igual al original
   (no se toca), igual a un contenido esperado registrado (se restaura) o tercero
   (``CONCURRENT_MODIFICATION``: no se toca ninguno).

La restauración es reintentable: si falla, el journal queda durable en
``RESTAURACION_FALLIDA`` y el próximo arranque repite la clasificación; un archivo ya
restaurado se clasifica como original y no se vuelve a escribir.

**Salida del tercero:** ``CONCURRENT_MODIFICATION`` se repite en cada arranque, así que la cierra el
operador (``autorizar_restauracion_por_operador``): copia lo actual en ``directorio_de_copias`` y recién
entonces lo registra como esperado. El reconciliador sigue siendo el único que restaura, con las pruebas de
arriba: en el próximo arranque o, si lo pide el botón de la ventana, en el acto. ``diagnosticar_pendiente`` dice
cuál es la salida de un journal pendiente (``QUE_HACER``).

**Fuera de alcance (PR 2c):** plazo de la siembra, escritura del marcador de
cuarentena y la evidencia de terminalidad del broker (``worker_exit``). El estado
``SIEMBRA_INDETERMINADA`` y el marcador existen acá para que 2c los use sin rediseñar
el journal. Este módulo no tiene call sites productivos: lo invoca sólo el consumidor
``bodyslide-config`` del reconciliador, que a su vez todavía no está cableado.

**Límites declarados:** en Windows no hay ``fsync`` de directorio (la entrada del
``os.replace`` queda a cargo del journaling de NTFS); cada escritura se relee y se
verifica. El checksum detecta corrupción y edición accidental, no a un adversario con
escritura sobre el directorio de estado: esa frontera es el ACL de solo-dueño.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import dataclasses
import enum
import hashlib
import json
import logging
import math
import os
import pathlib
import re
import stat
import sys
import threading
import time
import types
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final

import psutil

from sky_claw.aislamiento import maquina_del_perfil_aislado, perfil_aislado
from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.app.security.links import link_kind_or_raise, path_present
from sky_claw.config import SystemPaths
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness, _check_process_liveness
from sky_claw.local.mo2.vfs_quarantine import _lanzador

logger = logging.getLogger("SkyClaw.BodySlideJournal")

SCHEMA_VERSION: Final[int] = 1
NOMBRE_DEL_DIRECTORIO: Final[str] = "bodyslide_journal"

#: Los mismos tres archivos que el runner snapshotea (``bodyslide_runner._ARCHIVOS_DE_CONFIGURACION``).
ARCHIVOS_JOURNALEADOS: Final[tuple[str, ...]] = ("Config.xml", "BodySlide.xml", "BuildSelection.xml")
#: El que Sky-Claw escribe antes de TODO spawn.
ARCHIVO_SEMBRADO: Final[str] = "Config.xml"
#: Todos los que Sky-Claw puede escribir antes del spawn (PR 4c-1a, brief 4c D-N5): ``BuildSelection.xml``
#: solo cuando el plan declaró ganadores. Congelado por igualdad literal en
#: ``tests/test_bodyslide_journal_build_selection.py``.
ARCHIVOS_SEMBRABLES: Final[tuple[str, ...]] = (ARCHIVO_SEMBRADO, "BuildSelection.xml")
#: Huella de "el archivo no existe": original ausente o borrado por la corrida.
AUSENTE: Final[str] = "ausente"
#: Son XML de configuración chicos; uno más grande no es de BodySlide y no se journalea.
MAX_BYTES_POR_ARCHIVO: Final[int] = 4 * 1024 * 1024
_MAX_BYTES_DEL_JOURNAL: Final[int] = 8 * MAX_BYTES_POR_ARCHIVO
_MAX_ESPERADOS: Final[int] = 4
NOMBRE_DEL_MARCADOR_DE_CUARENTENA: Final[str] = "bodyslide-meshes.cuarentena.json"
NOMBRE_DEL_DIRECTORIO_DE_COPIAS: Final[str] = "copias"

_HEX32: Final = re.compile(r"[0-9a-f]{32}")
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
_NOMBRE_DE_JOURNAL: Final = re.compile(r"([0-9a-f]{32})\.json")
#: Temporal que dejan la siembra y la restauración (mismo patrón que ``bodyslide_config``).
_TEMPORAL_PROPIO: Final = re.compile(r"(Config\.xml|BodySlide\.xml|BuildSelection\.xml)\.[0-9a-f]{32}\.tmp")
_O_BINARY: Final[int] = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_REINTENTOS_DE_REEMPLAZO: Final[int] = 5


class EstadoDelJournal(enum.StrEnum):
    """Estado transaccional. Congelado por igualdad literal en ``tests/test_bodyslide_journal.py``."""

    PREPARADO = "PREPARADO"
    #: Reservado para PR 2c (C3): el plazo de la siembra venció con el hilo vivo.
    SIEMBRA_INDETERMINADA = "SIEMBRA_INDETERMINADA"
    SEMBRADO = "SEMBRADO"
    LANZADO = "LANZADO"
    TERMINAL = "TERMINAL"
    RESTAURACION_FALLIDA = "RESTAURACION_FALLIDA"
    RESTAURADO = "RESTAURADO"


_E = EstadoDelJournal

#: Transiciones autorizadas. ``LANZADO`` sólo sale a ``TERMINAL``: sin terminalidad
#: registrada no existe ningún camino a restaurar. ``RESTAURACION_FALLIDA`` sólo se
#: alcanza desde estados con terminalidad probada (nunca lanzado, o terminal).
TRANSICIONES: Final[Mapping[EstadoDelJournal, frozenset[EstadoDelJournal]]] = types.MappingProxyType(
    {
        _E.PREPARADO: frozenset({_E.SEMBRADO, _E.SIEMBRA_INDETERMINADA, _E.RESTAURADO, _E.RESTAURACION_FALLIDA}),
        _E.SIEMBRA_INDETERMINADA: frozenset({_E.SEMBRADO, _E.RESTAURADO, _E.RESTAURACION_FALLIDA}),
        _E.SEMBRADO: frozenset({_E.LANZADO, _E.RESTAURADO, _E.RESTAURACION_FALLIDA}),
        _E.LANZADO: frozenset({_E.TERMINAL}),
        _E.TERMINAL: frozenset({_E.RESTAURADO, _E.RESTAURACION_FALLIDA}),
        _E.RESTAURACION_FALLIDA: frozenset({_E.RESTAURADO, _E.RESTAURACION_FALLIDA}),
        _E.RESTAURADO: frozenset(),
    }
)

#: Desde dónde puede restaurar la transacción VIVA (su propio proceso prueba que no hay
#: otro escritor). ``SIEMBRA_INDETERMINADA`` queda afuera: el hilo puede seguir vivo (C3).
_RESTAURABLES_EN_VIVO: Final[frozenset[EstadoDelJournal]] = frozenset(
    {_E.PREPARADO, _E.SEMBRADO, _E.TERMINAL, _E.RESTAURACION_FALLIDA}
)

CLAVES_DEL_JOURNAL: Final[frozenset[str]] = frozenset(
    {
        "schema_version",
        "run_id",
        "generacion",
        "estado",
        "maquina",
        "instancia",
        "directorio",
        "directorio_volumen",
        "directorio_indice",
        "duenio_pid",
        "duenio_creado",
        "arranque_del_sistema",
        "archivos",
        "integridad",
    }
)
CLAVES_DE_ARCHIVO: Final[frozenset[str]] = frozenset({"nombre", "original_b64", "original_sha256", "esperados_sha256"})


class Veredicto(enum.StrEnum):
    """Resultado de una recuperación. Los tres compartidos se llaman igual que en ``EstadoBodySlide``."""

    RESTAURADO = "RESTAURADO"
    SIN_CAMBIOS = "SIN_CAMBIOS"
    SIN_JOURNAL = "SIN_JOURNAL"
    CONCURRENT_MODIFICATION = "CONCURRENT_MODIFICATION"
    RESTORE_FAILED = "RESTORE_FAILED"
    HOLD_TERMINALITY_UNKNOWN = "HOLD_TERMINALITY_UNKNOWN"
    HOLD_MUTACION_EN_VUELO = "HOLD_MUTACION_EN_VUELO"
    HOLD_JOURNAL_CORRUPTO = "HOLD_JOURNAL_CORRUPTO"
    HOLD_IDENTIDAD = "HOLD_IDENTIDAD"
    HOLD_RUTA_NO_CONFIABLE = "HOLD_RUTA_NO_CONFIABLE"
    HOLD_CUARENTENA = "HOLD_CUARENTENA"


class SalidaDelPendiente(enum.StrEnum):
    """Qué cierra un journal pendiente. Congelada en ``tests/test_bodyslide_restaurar_original.py``."""

    REABRIR = "REABRIR"
    LIBERAR_CUARENTENA = "LIBERAR_CUARENTENA"
    CONFIRMAR_TERMINALIDAD = "CONFIRMAR_TERMINALIDAD"
    RESTAURAR_ORIGINAL = "RESTAURAR_ORIGINAL"
    QUITAR_ENLACE = "QUITAR_ENLACE"
    APARTAR_ARCHIVO = "APARTAR_ARCHIVO"
    PEDIR_AYUDA = "PEDIR_AYUDA"
    #: Las cuatro que siguen son del journal de publicación (``publicacion_de_mod.diagnosticar``).
    REABRIR_PUBLICACION = "REABRIR_PUBLICACION"
    ABRIR_OTRO_MO2 = "ABRIR_OTRO_MO2"
    QUITAR_ENLACE_DEL_MOD = "QUITAR_ENLACE_DEL_MOD"
    DEVOLVER_EL_MOD = "DEVOLVER_EL_MOD"


def _comando_del_operador(accion: str) -> str:
    """El comando entero, con su programa y el lugar de la evidencia: se copia, se completa y se corre."""
    return (
        f"`{_lanzador()} --mode bodyslide-recovery --bodyslide-recovery-action {accion} "
        '--bodyslide-evidence "<qué verificaste>"`'
    )


#: El botón de «Forjar Cuerpos». Vive acá porque el texto de abajo lo nombra y la ventana lo dibuja: son el mismo.
TEXTO_DEL_BOTON_DE_RESTAURAR: Final[str] = "Volver a la configuración anterior"

#: Lo que lee el usuario, después de «Para volver a construir: ». El ancla sigue cada texto hasta cerrar el journal.
QUE_HACER: Final[Mapping[SalidaDelPendiente, str]] = types.MappingProxyType(
    {
        SalidaDelPendiente.REABRIR: (
            "cerrá Sky-Claw y volvé a abrirlo. Al arrancar restaura sola la configuración de BodySlide."
        ),
        SalidaDelPendiente.LIBERAR_CUARENTENA: (
            "cerrá Sky-Claw y BodySlide, corré este comando, escribiendo entre las comillas qué verificaste: "
            f"{_comando_del_operador('release-quarantine')}. Después volvé a abrir Sky-Claw."
        ),
        SalidaDelPendiente.CONFIRMAR_TERMINALIDAD: (
            "cerrá Sky-Claw, MO2 y BodySlide, volvé a abrir Sky-Claw y, en «Forjar Cuerpos», tocá "
            f"«{TEXTO_DEL_BOTON_DE_RESTAURAR}». Si ahí dice que MO2 está en cuarentena, seguí también lo que indica. "
            "Si preferís la terminal, con los tres cerrados corré estos dos "
            f"comandos, escribiendo entre las comillas qué verificaste: `{_lanzador()} --mode vfs-quarantine --vfs-quarantine-action release --vfs-evidence "
            f'"<qué verificaste>"` y {_comando_del_operador("confirm-terminal")}. Después volvé a abrir Sky-Claw.'
        ),
        SalidaDelPendiente.RESTAURAR_ORIGINAL: (
            "la configuración de BodySlide cambió después de esa construcción y Sky-Claw no la pisa sin tu permiso. "
            "Cerrá Sky-Claw, BodySlide y Outfit Studio, volvé a abrir Sky-Claw y, en «Forjar Cuerpos», tocá "
            f"«{TEXTO_DEL_BOTON_DE_RESTAURAR}»: guarda una copia de la configuración actual y repone la que tenías "
            "antes de construir. Si preferís la terminal, con los tres cerrados corré este comando, escribiendo entre "
            f"las comillas qué verificaste: {_comando_del_operador('restore-original')}. Después volvé a abrir Sky-Claw."
        ),
        SalidaDelPendiente.QUITAR_ENLACE: (
            "un archivo de configuración de BodySlide es un enlace o no es un archivo normal. Reemplazalo por un "
            "archivo normal, o sacalo de la carpeta, y volvé a abrir Sky-Claw."
        ),
        SalidaDelPendiente.APARTAR_ARCHIVO: (
            f"un archivo de configuración de BodySlide pasa los {MAX_BYTES_POR_ARCHIVO // 1024**2} MB y Sky-Claw no lo "
            "copia. Movelo a otra carpeta, sin borrarlo, y volvé a intentar: el mensaje te dice cómo seguir."
        ),
        SalidaDelPendiente.PEDIR_AYUDA: (
            "el registro de esa construcción está dañado o es de otra PC, y ningún comando lo cierra. No borres nada "
            "y pedí ayuda con este mensaje."
        ),
        SalidaDelPendiente.REABRIR_PUBLICACION: (
            "cerrá Sky-Claw, MO2 y el juego, y volvé a abrir Sky-Claw. Al arrancar resuelve solo lo que quedó a medias."
        ),
        SalidaDelPendiente.ABRIR_OTRO_MO2: (
            "eso quedó a medias en otra carpeta de mods. Abrí Sky-Claw con el MO2 de esa carpeta: al arrancar lo "
            "resuelve solo."
        ),
        SalidaDelPendiente.QUITAR_ENLACE_DEL_MOD: (
            "una carpeta que Sky-Claw tiene que mover es un enlace o no es una carpeta. Reemplazala por una carpeta "
            "normal, con su contenido, y volvé a abrir Sky-Claw."
        ),
        SalidaDelPendiente.DEVOLVER_EL_MOD: (
            "falta la carpeta de un mod que Sky-Claw había armado. Si la moviste o la borraste, devolvela a su lugar y "
            "volvé a abrir Sky-Claw. Si ya no la tenés, no borres nada más y pedí ayuda con este mensaje."
        ),
    }
)


def que_hacer_con(salida: SalidaDelPendiente, exe: pathlib.Path | None = None) -> str:
    """``QUE_HACER`` con ``--bodyslide-exe`` en las acciones que van sobre UNA instalación.

    Sin él, el comando copiado actúa sobre la de la config, que puede no ser la del mensaje.
    ``release-quarantine`` no lo lleva: la cuarentena es del recurso, no de una instalación.
    """
    texto = QUE_HACER[salida]
    if exe is None:
        return texto
    for accion in ("confirm-terminal", "restore-original"):
        texto = texto.replace(f"-action {accion} ", f'-action {accion} --bodyslide-exe "{exe.absolute()}" ')
    return texto


class JournalError(Exception):
    """Base de los errores del journal: la transacción no puede seguir sin violar la propiedad."""


class JournalCorruptoError(JournalError):
    """El journal no es legible, no es del schema v1 cerrado o no es un archivo regular propio."""


class JournalOcupadoError(JournalError):
    """Ya hay un journal pendiente para esta instancia: primero hay que recuperarlo."""


class TransicionNoAutorizadaError(JournalError):
    """La transición pedida no está en ``TRANSICIONES``."""


class ModificacionConcurrenteError(JournalError):
    """Un archivo cambió por fuera de la transacción: no se escribe encima."""


class ArchivoDemasiadoGrandeError(ModificacionConcurrenteError):
    """Es un archivo normal, pero pasa ``MAX_BYTES_POR_ARCHIVO``."""


class TransicionSinConfirmarError(JournalError):
    """La transición pudo quedar en disco y no se la pudo releer: no se puede decir que no cambió nada."""


class PrecondicionDelJournalError(JournalError):
    """No se puede abrir una transacción segura (identidad, enlaces, tamaño)."""


@dataclass(frozen=True, slots=True)
class IdentidadDeEjecucion:
    """Máquina e instancia de BodySlide a las que pertenece un journal."""

    maquina: str
    instancia: str


@dataclass(frozen=True, slots=True)
class IdentidadDeProceso:
    """Dueño del journal: pid más hora de creación (un pid solo se recicla)."""

    pid: int
    creado: float

    @classmethod
    def actual(cls) -> IdentidadDeProceso:
        proceso = psutil.Process(os.getpid())
        return cls(pid=proceso.pid, creado=proceso.create_time())


@dataclass(frozen=True, slots=True)
class InformeDeRecuperacion:
    """Qué decidió la recuperación de un journal. ``restaurados`` son nombres de archivo."""

    veredicto: Veredicto
    journal: pathlib.Path
    detalle: str = ""
    restaurados: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DiagnosticoDelPendiente:
    """Qué cierra un journal pendiente y por qué. Es una lectura: no autoriza ni escribe nada."""

    salida: SalidaDelPendiente
    detalle: str = ""
    exe: pathlib.Path | None = None
    #: El disco no contestó: la salida es «reintentá», no algo comprobado. No alcanza para ofrecer una recuperación.
    sin_comprobar: bool = False

    @property
    def que_hacer(self) -> str:
        """El texto para el usuario, con el detalle: «pedí ayuda con este mensaje» necesita que esté."""
        return que_hacer_con(self.salida, self.exe) + (f" Detalle: {self.detalle}" if self.detalle else "")


@dataclass(frozen=True, slots=True)
class RestauracionAutorizada:
    """Qué autorizó el operador."""

    run_id: str
    ajenos: tuple[str, ...] = ()
    copia: pathlib.Path | None = None
    #: ``False``: no había nada que autorizar y no se escribió nada. Una corrida cortada se cierra aunque nadie haya
    #: cambiado la config, así que «sin ``ajenos``» no alcanza para saberlo.
    cambio: bool = False


@dataclass(frozen=True, slots=True)
class ArchivoDelJournal:
    nombre: str
    original: bytes | None
    original_sha256: str | None
    esperados_sha256: tuple[str, ...]

    @property
    def huella_original(self) -> str:
        return self.original_sha256 if self.original_sha256 is not None else AUSENTE

    def como_dict(self) -> dict[str, Any]:
        return {
            "nombre": self.nombre,
            "original_b64": None if self.original is None else base64.b64encode(self.original).decode("ascii"),
            "original_sha256": self.original_sha256,
            "esperados_sha256": list(self.esperados_sha256),
        }


@dataclass(frozen=True, slots=True)
class DocumentoDeJournal:
    run_id: str
    generacion: str
    estado: EstadoDelJournal
    maquina: str
    instancia: str
    directorio: str
    directorio_volumen: int
    directorio_indice: int
    duenio_pid: int
    duenio_creado: float
    arranque_del_sistema: float
    archivos: tuple[ArchivoDelJournal, ...]

    def como_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "run_id": self.run_id,
            "generacion": self.generacion,
            "estado": self.estado.value,
            "maquina": self.maquina,
            "instancia": self.instancia,
            "directorio": self.directorio,
            "directorio_volumen": self.directorio_volumen,
            "directorio_indice": self.directorio_indice,
            "duenio_pid": self.duenio_pid,
            "duenio_creado": self.duenio_creado,
            "arranque_del_sistema": self.arranque_del_sistema,
            "archivos": [a.como_dict() for a in self.archivos],
        }


# ---------------------------------------------------------------------------
# Identidad
# ---------------------------------------------------------------------------


def identidad_de_maquina() -> str | None:
    """``MachineGuid`` (Windows) o ``/etc/machine-id``; ``None`` si no se puede saber.

    Con el perfil aislado no se lee la máquina real (``AGENTS.md``, perfil aislado): vale solo la
    que declaró el rig (``SKYCLAW_ISOLATED_MACHINE_ID``). Sin ella la identidad queda desconocida y
    toda recuperación es ``HOLD_IDENTIDAD``.
    """
    if perfil_aislado():
        return maquina_del_perfil_aislado()
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
            ) as clave:
                valor, _tipo = winreg.QueryValueEx(clave, "MachineGuid")
        except OSError:
            return None
        return valor if isinstance(valor, str) and valor else None
    try:
        texto = pathlib.Path("/etc/machine-id").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return texto or None


def _identidad_fisica(directorio: pathlib.Path) -> tuple[str, int, int]:
    """Ruta canónica + volumen + índice del directorio. Un enlace no tiene identidad propia."""
    if link_kind_or_raise(directorio) is not None:
        raise PrecondicionDelJournalError(f"'{directorio}' es un enlace: no se journalea a través de enlaces")
    absoluto = os.path.normcase(os.path.abspath(directorio))
    estado = os.lstat(absoluto)
    if not stat.S_ISDIR(estado.st_mode):
        raise PrecondicionDelJournalError(f"'{directorio}' no es un directorio")
    return absoluto, estado.st_dev, estado.st_ino


def identidad_de_instancia(exe_dir: pathlib.Path) -> str:
    """Identidad de la instalación de BodySlide: ruta canónica, volumen e índice físico."""
    absoluto, volumen, indice = _identidad_fisica(exe_dir)
    return hashlib.sha256(f"{absoluto}\0{volumen}\0{indice}".encode()).hexdigest()[:32]


def identidad_actual(exe_dir: pathlib.Path) -> IdentidadDeEjecucion | None:
    """Identidad de esta máquina e instancia, o ``None`` si alguna no se puede establecer."""
    maquina = identidad_de_maquina()
    if maquina is None:
        return None
    try:
        return IdentidadDeEjecucion(maquina=maquina, instancia=identidad_de_instancia(exe_dir))
    except (OSError, JournalError):
        return None


# ---------------------------------------------------------------------------
# Serialización y validación del schema v1 cerrado
# ---------------------------------------------------------------------------


def _sha256(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _canonico(datos: Mapping[str, Any]) -> bytes:
    return json.dumps(datos, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _con_integridad(datos: Mapping[str, Any]) -> dict[str, Any]:
    """Copia de ``datos`` con ``integridad`` recalculada sobre el resto de los campos."""
    sin = {k: v for k, v in datos.items() if k != "integridad"}
    return {**sin, "integridad": _sha256(_canonico(sin))}


def _serializar(datos: Mapping[str, Any]) -> bytes:
    return json.dumps(datos, sort_keys=True, indent=2, ensure_ascii=True).encode("ascii") + b"\n"


def _corrupto(ruta: pathlib.Path, razon: str) -> JournalCorruptoError:
    return JournalCorruptoError(f"journal '{ruta.name}' corrupto: {razon}")


def _entero(valor: Any) -> bool:
    return isinstance(valor, int) and not isinstance(valor, bool)


def _real_finito(valor: Any) -> bool:
    """Real JSON finito y representable como float (``True``/``False`` no cuentan).

    ``10**400`` es JSON válido de pocos bytes, pero ``math.isfinite`` lanza ``OverflowError`` al
    convertirlo (review CodeRabbit #1060): ese error escapaba de la recuperación en vez de ser HOLD.
    """
    if not (isinstance(valor, float) or _entero(valor)):
        return False
    try:
        return math.isfinite(valor)
    except OverflowError:
        return False


def _texto_hex(valor: Any, patron: re.Pattern[str]) -> bool:
    return isinstance(valor, str) and patron.fullmatch(valor) is not None


def _parsear_archivo(ruta: pathlib.Path, crudo: Any, nombre_esperado: str) -> ArchivoDelJournal:
    if not isinstance(crudo, dict) or set(crudo) != CLAVES_DE_ARCHIVO:
        raise _corrupto(ruta, f"entrada de archivo fuera de schema ({nombre_esperado})")
    if crudo["nombre"] != nombre_esperado:
        raise _corrupto(ruta, f"archivo inesperado {crudo['nombre']!r} (se esperaba {nombre_esperado!r})")
    b64, sha = crudo["original_b64"], crudo["original_sha256"]
    original: bytes | None
    if b64 is None and sha is None:
        original = None
    elif isinstance(b64, str) and _texto_hex(sha, _HEX64):
        try:
            original = base64.b64decode(b64.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise _corrupto(ruta, f"base64 inválido en {nombre_esperado}") from exc
        if len(original) > MAX_BYTES_POR_ARCHIVO or _sha256(original) != sha:
            raise _corrupto(ruta, f"bytes originales de {nombre_esperado} no coinciden con su hash")
    else:
        raise _corrupto(ruta, f"original de {nombre_esperado} incoherente")
    esperados = crudo["esperados_sha256"]
    if (
        not isinstance(esperados, list)
        or len(esperados) > _MAX_ESPERADOS
        or len(set(esperados)) != len(esperados)
        or not all(e == AUSENTE or _texto_hex(e, _HEX64) for e in esperados)
    ):
        raise _corrupto(ruta, f"esperados de {nombre_esperado} fuera de schema")
    return ArchivoDelJournal(
        nombre=nombre_esperado,
        original=original,
        original_sha256=sha,
        esperados_sha256=tuple(esperados),
    )


def _parsear(ruta: pathlib.Path, crudo: bytes) -> DocumentoDeJournal:
    """Valida el schema v1 por IGUALDAD de claves y el checksum; cualquier desvío es corrupto."""
    try:
        datos = json.loads(crudo.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _corrupto(ruta, f"no es JSON legible ({exc})") from exc
    if not isinstance(datos, dict) or set(datos) != CLAVES_DEL_JOURNAL:
        raise _corrupto(ruta, "claves fuera del schema v1")
    if datos["integridad"] != _sha256(_canonico({k: v for k, v in datos.items() if k != "integridad"})):
        raise _corrupto(ruta, "el checksum de integridad no coincide")
    if not _entero(datos["schema_version"]) or datos["schema_version"] != SCHEMA_VERSION:
        raise _corrupto(ruta, f"schema_version no soportada: {datos['schema_version']!r}")
    for clave in ("run_id", "generacion", "instancia"):
        if not _texto_hex(datos[clave], _HEX32):
            raise _corrupto(ruta, f"{clave} inválido")
    nombre = _NOMBRE_DE_JOURNAL.fullmatch(ruta.name)
    if nombre is None or nombre.group(1) != datos["instancia"]:
        raise _corrupto(ruta, "la instancia no coincide con el nombre del journal")
    if datos["estado"] not in {e.value for e in EstadoDelJournal}:
        raise _corrupto(ruta, f"estado desconocido {datos['estado']!r}")
    if not isinstance(datos["maquina"], str) or not datos["maquina"]:
        raise _corrupto(ruta, "maquina inválida")
    if not isinstance(datos["directorio"], str) or not os.path.isabs(datos["directorio"]):
        raise _corrupto(ruta, "directorio no absoluto")
    for clave in ("directorio_volumen", "directorio_indice"):
        if not _entero(datos[clave]) or datos[clave] < 0:
            raise _corrupto(ruta, f"{clave} inválido")
    # pid > 0: un pid <= 0 se lee como "dueño muerto" y autorizaría a restaurar.
    if not _entero(datos["duenio_pid"]) or datos["duenio_pid"] <= 0:
        raise _corrupto(ruta, "duenio_pid inválido")
    for clave in ("duenio_creado", "arranque_del_sistema"):
        if not _real_finito(datos[clave]):
            raise _corrupto(ruta, f"{clave} inválido")
    archivos = datos["archivos"]
    if not isinstance(archivos, list) or len(archivos) != len(ARCHIVOS_JOURNALEADOS):
        raise _corrupto(ruta, "lista de archivos fuera de schema")
    return DocumentoDeJournal(
        run_id=datos["run_id"],
        generacion=datos["generacion"],
        estado=EstadoDelJournal(datos["estado"]),
        maquina=datos["maquina"],
        instancia=datos["instancia"],
        directorio=datos["directorio"],
        directorio_volumen=datos["directorio_volumen"],
        directorio_indice=datos["directorio_indice"],
        duenio_pid=datos["duenio_pid"],
        duenio_creado=float(datos["duenio_creado"]),
        arranque_del_sistema=float(datos["arranque_del_sistema"]),
        archivos=tuple(
            _parsear_archivo(ruta, crudo_archivo, nombre_archivo)
            for crudo_archivo, nombre_archivo in zip(archivos, ARCHIVOS_JOURNALEADOS, strict=True)
        ),
    )


# ---------------------------------------------------------------------------
# Primitivas de disco
# ---------------------------------------------------------------------------


def _fsync_directorio(directorio: pathlib.Path) -> None:
    """Durabilidad de la entrada de directorio en POSIX. Windows no expone ``fsync`` de directorio."""
    if sys.platform == "win32":
        return
    try:
        fd = os.open(directorio, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _O_NOFOLLOW)
    except OSError:
        return
    try:
        with contextlib.suppress(OSError):
            os.fsync(fd)
    finally:
        os.close(fd)


def _escribir_y_sincronizar(ruta: pathlib.Path, blob: bytes) -> None:
    """Crea ``ruta`` con ``O_EXCL`` (nunca reemplaza), escribe todo y hace ``fsync``."""
    fd = os.open(ruta, os.O_CREAT | os.O_EXCL | os.O_WRONLY | _O_BINARY, 0o600)
    try:
        vista = memoryview(blob)
        while vista:
            escritos = os.write(fd, vista)
            vista = vista[escritos:]
        os.fsync(fd)
    except BaseException:
        # Un archivo a medio escribir no queda en disco (disco lleno, AV): ni un
        # temporal huérfano ni un journal truncado que bloquee la instancia.
        os.close(fd)
        with contextlib.suppress(OSError):
            ruta.unlink()
        raise
    os.close(fd)


def _reemplazar_con_reintentos(origen: pathlib.Path, destino: pathlib.Path) -> None:
    """``os.replace`` tolerando el bloqueo transitorio de un lector concurrente en Windows."""
    espera = 0.02
    for intento in range(1, _REINTENTOS_DE_REEMPLAZO + 1):
        try:
            os.replace(origen, destino)
            return
        except PermissionError:
            if intento == _REINTENTOS_DE_REEMPLAZO:
                raise
            time.sleep(espera)
            espera *= 2


def _crear_temporal(destino: pathlib.Path, blob: bytes) -> pathlib.Path:
    temporal = destino.with_name(f"{destino.name}.{uuid.uuid4().hex}.tmp")
    _escribir_y_sincronizar(temporal, blob)
    return temporal


def _publicar_temporal(temporal: pathlib.Path, destino: pathlib.Path) -> None:
    try:
        _reemplazar_con_reintentos(temporal, destino)
    except BaseException:
        with contextlib.suppress(OSError):
            temporal.unlink()
        raise
    _fsync_directorio(destino.parent)


def _reemplazar_atomico(destino: pathlib.Path, blob: bytes) -> None:
    """Temporal propio en el mismo directorio + ``fsync`` + ``os.replace``: nunca un archivo truncado."""
    _publicar_temporal(_crear_temporal(destino, blob), destino)


def _retirar(destino: pathlib.Path) -> None:
    destino.unlink()
    _fsync_directorio(destino.parent)


def _tipo_de_enlace(ruta: pathlib.Path) -> str | None:
    """``AUSENTE`` si no existe, el tipo de enlace si es uno, ``None`` si es una entrada real.

    ``link_kind_or_raise`` devuelve ``None`` tanto para "no es enlace" como para "no
    existe"; acá las dos respuestas deciden cosas distintas, así que se separan con un
    ``lstat`` (que no sigue el enlace).
    """
    try:
        os.lstat(ruta)
    except FileNotFoundError:
        return AUSENTE
    return link_kind_or_raise(ruta)


def _contenido_actual(destino: pathlib.Path) -> bytes | None:
    """Bytes del archivo, ``None`` si no existe. Un enlace o algo que no es archivo es ajeno."""
    tipo = _tipo_de_enlace(destino)
    if tipo == AUSENTE:
        return None
    if tipo is not None:
        raise ModificacionConcurrenteError(f"'{destino.name}' es un enlace")
    fd = os.open(destino, os.O_RDONLY | _O_BINARY | _O_NOFOLLOW)
    try:
        estado = os.fstat(fd)
        if not stat.S_ISREG(estado.st_mode):
            raise ModificacionConcurrenteError(f"'{destino.name}' no es un archivo regular")
        if estado.st_size > MAX_BYTES_POR_ARCHIVO:
            raise ArchivoDemasiadoGrandeError(f"'{destino.name}' excede el tamaño de una config de BodySlide")
        with os.fdopen(fd, "rb", closefd=False) as archivo:
            return archivo.read(MAX_BYTES_POR_ARCHIVO + 1)
    finally:
        os.close(fd)


def _huella_de(contenido: bytes | None) -> str:
    return AUSENTE if contenido is None else _sha256(contenido)


def _huella_actual(destino: pathlib.Path) -> str:
    """SHA-256 del archivo, ``AUSENTE`` si no existe."""
    return _huella_de(_contenido_actual(destino))


def _leer_original(destino: pathlib.Path) -> bytes | None:
    tipo = _tipo_de_enlace(destino)
    if tipo == AUSENTE:
        return None
    if tipo is not None:
        raise PrecondicionDelJournalError(f"'{destino}' es un enlace: la siembra no escribe a través de enlaces")
    if not destino.is_file():
        raise PrecondicionDelJournalError(f"'{destino}' no es un archivo regular")
    blob = destino.read_bytes()
    if len(blob) > MAX_BYTES_POR_ARCHIVO:
        raise PrecondicionDelJournalError(f"'{destino}' excede {MAX_BYTES_POR_ARCHIVO} bytes")
    return blob


def leer_config_original(destino: pathlib.Path) -> bytes | None:
    """Lee una config de BodySlide con las mismas reglas que el snapshot (sin enlaces, con tope)."""
    return _leer_original(destino)


def _retirar_temporales_huerfanos(exe_dir: pathlib.Path) -> None:
    """Retira sólo temporales con el patrón propio que sean archivos regulares (C1 paso 2)."""
    try:
        entradas = list(exe_dir.iterdir())
    except OSError:
        return
    for entrada in entradas:
        if _TEMPORAL_PROPIO.fullmatch(entrada.name) is None:
            continue
        try:
            if link_kind_or_raise(entrada) is None and entrada.is_file():
                entrada.unlink()
        except OSError:
            logger.warning("No se pudo retirar el temporal huérfano '%s'", entrada, exc_info=True)


# ---------------------------------------------------------------------------
# Almacén
# ---------------------------------------------------------------------------


class AlmacenDeJournal:
    """Directorio de journals, uno por instancia, bajo ``SystemPaths.runtime_state_dir()``.

    La base es durable y no relativa al cwd (misma lección que ADR 0011). El directorio
    se endurece a solo-dueño al crearlo; en Windows el ACL ``(OI)(CI)`` lo heredan los
    journals que se crean adentro.
    """

    def __init__(
        self,
        directorio: pathlib.Path | None = None,
        *,
        endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
    ) -> None:
        self._directorio = directorio
        self._endurecer = endurecer

    @property
    def directorio(self) -> pathlib.Path:
        if self._directorio is not None:
            return self._directorio
        return SystemPaths.runtime_state_dir() / NOMBRE_DEL_DIRECTORIO

    @property
    def marcador_de_cuarentena(self) -> pathlib.Path:
        """Marcador persistente de cuarentena del recurso (lo escribe PR 2c; acá sólo se respeta)."""
        return self.directorio / NOMBRE_DEL_MARCADOR_DE_CUARENTENA

    @property
    def directorio_de_copias(self) -> pathlib.Path:
        """Copias de config del usuario, una carpeta por restauración autorizada. Sky-Claw no las borra."""
        return self.directorio / NOMBRE_DEL_DIRECTORIO_DE_COPIAS

    def ruta_de(self, instancia: str) -> pathlib.Path:
        if _HEX32.fullmatch(instancia) is None:
            raise ValueError(f"instancia inválida: {instancia!r}")
        return self.directorio / f"{instancia}.json"

    def listar(self) -> list[pathlib.Path]:
        try:
            entradas = list(self.directorio.iterdir())
        except FileNotFoundError:
            return []
        return sorted(e for e in entradas if _NOMBRE_DE_JOURNAL.fullmatch(e.name) is not None)

    def asegurar_directorio(self) -> pathlib.Path:
        directorio = self.directorio
        if _tipo_de_enlace(directorio) not in {None, AUSENTE}:
            raise PrecondicionDelJournalError(f"el directorio de journals '{directorio}' es un enlace")
        try:
            directorio.mkdir(parents=True)
        except FileExistsError:
            pass
        else:
            self._endurecer(directorio)
        if link_kind_or_raise(directorio) is not None or not directorio.is_dir():
            raise PrecondicionDelJournalError(f"el directorio de journals '{directorio}' no es un directorio propio")
        return directorio

    def leer(self, ruta: pathlib.Path) -> DocumentoDeJournal:
        """Lee y valida un journal. ``FileNotFoundError`` si no existe; ``JournalCorruptoError`` si no es válido."""
        if ruta.parent != self.directorio or _NOMBRE_DE_JOURNAL.fullmatch(ruta.name) is None:
            raise _corrupto(ruta, "ruta fuera del directorio de journals")
        return _parsear(ruta, _leer_bytes_propios(ruta))


def _leer_bytes_propios(ruta: pathlib.Path) -> bytes:
    """Bytes de un journal que es un archivo regular propio: sin enlaces, un solo enlace duro y acotado.

    La comparte el journal de publicación (``bodyslide_publicacion``): misma frontera, un solo lugar.

    Raises:
        FileNotFoundError: no existe.
        JournalCorruptoError: es un enlace, no es regular, tiene otro enlace duro o excede el tamaño.
    """
    try:
        tipo = _tipo_de_enlace(ruta)
    except OSError as exc:
        raise _corrupto(ruta, f"no se pudo inspeccionar ({exc})") from exc
    if tipo == AUSENTE:
        raise FileNotFoundError(ruta)
    if tipo is not None:
        raise _corrupto(ruta, "es un enlace")
    try:
        fd = os.open(ruta, os.O_RDONLY | _O_BINARY | _O_NOFOLLOW)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise _corrupto(ruta, f"no se pudo abrir ({exc})") from exc
    try:
        estado = os.fstat(fd)
        if not stat.S_ISREG(estado.st_mode):
            raise _corrupto(ruta, "no es un archivo regular")
        if estado.st_nlink != 1:
            raise _corrupto(ruta, f"tiene {estado.st_nlink} enlaces duros")
        if estado.st_size > _MAX_BYTES_DEL_JOURNAL:
            raise _corrupto(ruta, "excede el tamaño máximo")
        with os.fdopen(fd, "rb", closefd=False) as archivo:
            crudo = archivo.read(_MAX_BYTES_DEL_JOURNAL + 1)
    finally:
        os.close(fd)
    return crudo


def _escribir_documento(ruta: pathlib.Path, documento: DocumentoDeJournal, *, exclusivo: bool) -> None:
    blob = _serializar(_con_integridad(documento.como_dict()))
    if exclusivo:
        _escribir_y_sincronizar(ruta, blob)
        _fsync_directorio(ruta.parent)
        return
    temporal = ruta.with_name(f".{ruta.name}.{uuid.uuid4().hex}.tmp")
    _escribir_y_sincronizar(temporal, blob)
    _publicar_temporal(temporal, ruta)


def _verificar_durable(almacen: AlmacenDeJournal, ruta: pathlib.Path, esperado: DocumentoDeJournal) -> None:
    """Relee lo escrito: la durabilidad se verifica, no se supone."""
    if almacen.leer(ruta) != esperado:
        raise JournalError(f"el journal '{ruta.name}' releído no coincide con lo escrito")


def _transicionar(
    almacen: AlmacenDeJournal,
    ruta: pathlib.Path,
    actual: DocumentoDeJournal,
    destino: EstadoDelJournal,
    *,
    archivos: tuple[ArchivoDelJournal, ...] | None = None,
) -> DocumentoDeJournal:
    """Escribe ``destino`` sólo si está autorizado y el journal en disco sigue siendo ``actual``.

    Raises:
        TransicionSinConfirmarError: la escritura falló y no se pudo comprobar que siga ``actual``. Cualquier
            otra excepción asegura que el journal no cambió.
    """
    if destino not in TRANSICIONES[actual.estado]:
        raise TransicionNoAutorizadaError(f"{actual.estado.value} → {destino.value} no está autorizada")
    try:
        en_disco = almacen.leer(ruta)
    except FileNotFoundError as exc:
        raise JournalError(f"el journal '{ruta.name}' desapareció a mitad de la transacción") from exc
    if en_disco != actual:
        raise JournalError(f"el journal '{ruta.name}' fue reemplazado por otra generación")
    nuevo = dataclasses.replace(
        actual,
        estado=destino,
        generacion=uuid.uuid4().hex,
        archivos=actual.archivos if archivos is None else archivos,
    )
    try:
        _escribir_documento(ruta, nuevo, exclusivo=False)
        _verificar_durable(almacen, ruta, nuevo)
    except (JournalError, OSError) as exc:
        try:
            intacto = almacen.leer(ruta) == actual
        except (JournalError, OSError):
            intacto = False
        if intacto:
            raise
        raise TransicionSinConfirmarError(
            f"no se pudo confirmar si el journal quedó en {destino.value} ({exc})"
        ) from exc
    return nuevo


def _archivos_con_lo_observado(
    documento: DocumentoDeJournal, exe_dir: pathlib.Path, *, conservar_sembrado: bool = False
) -> tuple[ArchivoDelJournal, ...]:
    """Lo que la corrida dejó en cada archivo al volverse terminal: es lo que después se restaura.

    Una sola implementación para los dos caminos que registran ``TERMINAL``: el runner
    (``marcar_terminal``) y el operador (``registrar_terminalidad_por_operador``).

    ``conservar_sembrado`` (camino del operador, decisión del propietario 2026-11-25, review
    CodeRabbit #1025): entre el cuelgue y la confirmación pueden pasar horas, así que lo que hay en
    disco no prueba que lo haya escrito la corrida. ``Config.xml`` conserva el hash de la siembra
    como único esperado: si alguien lo editó, la restauración lo ve como modificación concurrente y
    no escribe nada. Los demás archivos son estado propio de BodySlide y adoptan lo observado.
    """
    archivos = []
    for archivo in documento.archivos:
        # Review Codex #1147: todo archivo que Sky-Claw sembró conserva el hash de la siembra, no solo
        # ``Config.xml``. ``BuildSelection.xml`` sembrado se reconoce por tener esperado antes de TERMINAL
        # (solo la siembra lo registra); sin siembra sigue siendo estado propio de BodySlide.
        if conservar_sembrado and (
            archivo.nombre == ARCHIVO_SEMBRADO or (archivo.nombre in ARCHIVOS_SEMBRABLES and archivo.esperados_sha256)
        ):
            archivos.append(archivo)
            continue
        # Review CodeRabbit #1021: el proceso YA terminó; un archivo que no se puede
        # clasificar (enlace, no regular) no puede borrar esa evidencia. Queda sin
        # contenido esperado, así que nunca se restaura sobre él.
        try:
            observado: str | None = _huella_actual(exe_dir / archivo.nombre)
        except (ModificacionConcurrenteError, OSError):
            observado = None
        if observado is None or observado == archivo.huella_original:
            esperados: tuple[str, ...] = ()
        else:
            esperados = (observado,)
        archivos.append(dataclasses.replace(archivo, esperados_sha256=esperados))
    return tuple(archivos)


def _cerrar(ruta: pathlib.Path, exe_dir: pathlib.Path) -> None:
    """Retira el journal ya RESTAURADO, sus temporales propios y los temporales propios de la config."""
    _retirar(ruta)
    patron = re.compile(re.escape(f".{ruta.name}.") + r"[0-9a-f]{32}\.tmp")
    for entrada in ruta.parent.iterdir():
        if patron.fullmatch(entrada.name) is None:
            continue
        with contextlib.suppress(OSError):
            if _tipo_de_enlace(entrada) is None and entrada.is_file():
                entrada.unlink()
    _retirar_temporales_huerfanos(exe_dir)


def _restaurar(
    almacen: AlmacenDeJournal,
    ruta: pathlib.Path,
    documento: DocumentoDeJournal,
    exe_dir: pathlib.Path,
) -> tuple[InformeDeRecuperacion, DocumentoDeJournal]:
    """Clasifica todo, después restaura lo nuestro; un tercero frena todo. Reintentable."""
    nuestros: list[ArchivoDelJournal] = []
    for archivo in documento.archivos:
        destino = exe_dir / archivo.nombre
        try:
            huella = _huella_actual(destino)
        except ModificacionConcurrenteError as exc:
            return InformeDeRecuperacion(Veredicto.CONCURRENT_MODIFICATION, ruta, str(exc)), documento
        except OSError as exc:
            documento = _transicionar(almacen, ruta, documento, _E.RESTAURACION_FALLIDA)
            return InformeDeRecuperacion(Veredicto.RESTORE_FAILED, ruta, f"{archivo.nombre}: {exc}"), documento
        if huella == archivo.huella_original:
            continue
        if huella in archivo.esperados_sha256:
            nuestros.append(archivo)
            continue
        logger.warning(
            "BodySlide: '%s' tiene un contenido que la corrida %s no escribió; no se restaura nada.",
            destino,
            documento.run_id,
        )
        return (
            InformeDeRecuperacion(Veredicto.CONCURRENT_MODIFICATION, ruta, f"{archivo.nombre}: contenido de terceros"),
            documento,
        )

    # Un fallo en un archivo NO corta la restauración de los demás (review CodeRabbit
    # #1003, propiedad heredada de PR 1): cada archivo restaurado deja de ser "nuestro"
    # y el reintento sólo vuelve sobre los que fallaron.
    restaurados: list[str] = []
    fallos: list[str] = []
    for archivo in nuestros:
        destino = exe_dir / archivo.nombre
        # Review CodeRabbit #1021: se re-clasifica JUSTO antes de escribir. Un guardado
        # del usuario entre la clasificación y la escritura es de terceros: frena todo.
        try:
            huella = _huella_actual(destino)
        except ModificacionConcurrenteError as exc:
            return InformeDeRecuperacion(
                Veredicto.CONCURRENT_MODIFICATION, ruta, str(exc), tuple(restaurados)
            ), documento
        except OSError as exc:
            fallos.append(f"{archivo.nombre}: {exc}")
            continue
        if huella == archivo.huella_original:
            continue
        if huella not in archivo.esperados_sha256:
            return (
                InformeDeRecuperacion(
                    Veredicto.CONCURRENT_MODIFICATION,
                    ruta,
                    f"{archivo.nombre}: cambió durante la restauración",
                    tuple(restaurados),
                ),
                documento,
            )
        try:
            if archivo.original is None:
                _retirar(destino)
            else:
                _reemplazar_atomico(destino, archivo.original)
            if _huella_actual(destino) != archivo.huella_original:
                raise OSError(f"'{archivo.nombre}' no quedó igual al original tras restaurar")
        except (OSError, ModificacionConcurrenteError) as exc:
            fallos.append(f"{archivo.nombre}: {exc}")
            continue
        restaurados.append(archivo.nombre)
    if fallos:
        detalle = "; ".join(fallos)
        logger.error("BodySlide: falló la restauración de la corrida %s: %s", documento.run_id, detalle)
        documento = _transicionar(almacen, ruta, documento, _E.RESTAURACION_FALLIDA)
        return InformeDeRecuperacion(Veredicto.RESTORE_FAILED, ruta, detalle, tuple(restaurados)), documento

    documento = _transicionar(almacen, ruta, documento, _E.RESTAURADO)
    _cerrar(ruta, exe_dir)
    veredicto = Veredicto.RESTAURADO if restaurados else Veredicto.SIN_CAMBIOS
    return InformeDeRecuperacion(veredicto, ruta, restaurados=tuple(restaurados)), documento


# ---------------------------------------------------------------------------
# Transacción viva
# ---------------------------------------------------------------------------


class TransaccionDeConfig:
    """Una corrida con su journal. Cada método deja el estado durable ANTES de volver."""

    def __init__(
        self,
        *,
        almacen: AlmacenDeJournal,
        ruta: pathlib.Path,
        documento: DocumentoDeJournal,
        exe_dir: pathlib.Path,
        bytes_sembrados: bytes,
        build_selection: bytes | None = None,
    ) -> None:
        self._almacen = almacen
        self._ruta = ruta
        self._documento = documento
        self._exe_dir = exe_dir
        self._siembras: dict[str, bytes] = {ARCHIVO_SEMBRADO: bytes_sembrados}
        if build_selection is not None:
            self._siembras[ARCHIVOS_SEMBRABLES[1]] = build_selection
        #: ``True`` desde justo antes de la primera escritura sobre una config. ``PREPARADO`` solo no
        #: prueba que no se escribió: ``sembrar`` publica los archivos antes de registrar SEMBRADO.
        self._escritura_iniciada = False

    @property
    def ruta(self) -> pathlib.Path:
        return self._ruta

    @property
    def estado(self) -> EstadoDelJournal:
        return self._documento.estado

    @property
    def run_id(self) -> str:
        return self._documento.run_id

    @property
    def almacen(self) -> AlmacenDeJournal:
        return self._almacen

    def _tras_escribir_temporal(self) -> None:
        """Gancho de observación (tests de crash): el temporal de la siembra existe, el destino no cambió."""

    def _tras_reemplazar(self) -> None:
        """Gancho de observación (tests de crash): la siembra reemplazó el destino, falta registrar SEMBRADO."""

    def _exigir(self, destino: EstadoDelJournal) -> None:
        if destino not in TRANSICIONES[self.estado]:
            raise TransicionNoAutorizadaError(f"{self.estado.value} → {destino.value} no está autorizada")

    def _archivo(self, nombre: str) -> ArchivoDelJournal:
        return next(a for a in self._documento.archivos if a.nombre == nombre)

    def _verificar_journal(self) -> None:
        """El journal en disco sigue siendo el que esta transacción escribió (nadie lo reemplazó)."""
        try:
            en_disco = self._almacen.leer(self._ruta)
        except FileNotFoundError as exc:
            raise JournalError(f"el journal '{self._ruta.name}' desapareció a mitad de la transacción") from exc
        if en_disco != self._documento:
            raise JournalError(f"el journal '{self._ruta.name}' fue reemplazado por otra generación")

    def sembrar(self) -> None:
        """Escribe las siembras registradas en PREPARADO y deja SEMBRADO durable.

        Se verifican TODOS los originales antes de escribir el primero: un archivo ajeno no deja
        una siembra a medias. Un crash entre dos escrituras lo cubre la recuperación: cada archivo
        sembrado tiene su hash como esperado desde PREPARADO.
        """
        self._exigir(_E.SEMBRADO)
        self._verificar_journal()
        for nombre in self._siembras:
            destino = self._exe_dir / nombre
            if _huella_actual(destino) != self._archivo(nombre).huella_original:
                raise ModificacionConcurrenteError(f"'{destino}' cambió desde que se registró el original")
        for nombre, contenido in self._siembras.items():
            destino = self._exe_dir / nombre
            self._escritura_iniciada = True
            temporal = _crear_temporal(destino, contenido)
            self._tras_escribir_temporal()
            _publicar_temporal(temporal, destino)
            self._tras_reemplazar()
            if _huella_actual(destino) != _sha256(contenido):
                raise ModificacionConcurrenteError(f"'{destino}' no quedó con la siembra registrada")
        self._documento = _transicionar(self._almacen, self._ruta, self._documento, _E.SEMBRADO)

    def marcar_lanzado(self) -> None:
        """Se llama ANTES de pedir el spawn: sin esto, un crash no distingue "no arrancó"."""
        self._documento = _transicionar(self._almacen, self._ruta, self._documento, _E.LANZADO)

    def marcar_terminal(self) -> None:
        """Registra la terminalidad y lo que la corrida dejó en cada archivo (lo que luego se restaura)."""
        self._exigir(_E.TERMINAL)
        self._documento = _transicionar(
            self._almacen,
            self._ruta,
            self._documento,
            _E.TERMINAL,
            archivos=_archivos_con_lo_observado(self._documento, self._exe_dir),
        )

    def restaurar(self) -> InformeDeRecuperacion:
        """Restauración desde el proceso dueño (su vida prueba que no hay otro escritor)."""
        if self.estado not in _RESTAURABLES_EN_VIVO:
            raise TransicionNoAutorizadaError(f"no se restaura en vivo desde {self.estado.value}")
        self._verificar_journal()
        if self.estado is _E.PREPARADO and not self._escritura_iniciada:
            # Nada nuestro que deshacer: lo que haya cambiado es de terceros y queda como está. Sin
            # este cierre el journal seguía PREPARADO y bloqueaba la próxima corrida (review #1161).
            self._documento = _transicionar(self._almacen, self._ruta, self._documento, _E.RESTAURADO)
            _cerrar(self._ruta, self._exe_dir)
            return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, self._ruta)
        informe, self._documento = _restaurar(self._almacen, self._ruta, self._documento, self._exe_dir)
        return informe

    def diagnosticar(self, exe: pathlib.Path | None = None) -> DiagnosticoDelPendiente:
        """Qué cierra este journal si la corrida termina sin poder restaurar."""
        return diagnosticar_pendiente(
            self._ruta, almacen=self._almacen, maquina=self._documento.maquina, exe_dir=self._exe_dir, exe=exe
        )

    def abortar_sin_mutar(self) -> InformeDeRecuperacion:
        """Cierra un journal que nunca llegó a sembrar (precondición fallida antes de escribir)."""
        if self.estado is not _E.PREPARADO:
            raise TransicionNoAutorizadaError(f"abortar sin mutar exige PREPARADO, no {self.estado.value}")
        return self.restaurar()


def iniciar_transaccion(
    *,
    almacen: AlmacenDeJournal,
    identidad: IdentidadDeEjecucion,
    exe_dir: pathlib.Path,
    bytes_sembrados: bytes,
    build_selection: bytes | None = None,
    duenio: IdentidadDeProceso | None = None,
) -> TransaccionDeConfig:
    """Snapshotea los originales y deja PREPARADO durable ANTES de cualquier mutación.

    Exclusivo por instancia (``O_EXCL``): con un journal pendiente lanza
    ``JournalOcupadoError`` y no toca nada.
    """
    if not identidad.maquina:
        raise PrecondicionDelJournalError("identidad de máquina desconocida: no se abre una transacción irrecuperable")
    absoluto, volumen, indice = _identidad_fisica(exe_dir)
    if identidad.instancia != identidad_de_instancia(exe_dir):
        raise PrecondicionDelJournalError("la identidad de instancia no corresponde a la carpeta de BodySlide")
    siembras = {ARCHIVO_SEMBRADO: bytes_sembrados}
    if build_selection is not None:
        siembras[ARCHIVOS_SEMBRABLES[1]] = build_selection
    if any(len(contenido) > MAX_BYTES_POR_ARCHIVO for contenido in siembras.values()):
        raise PrecondicionDelJournalError("la siembra excede el tamaño de una config de BodySlide")
    archivos = []
    for nombre in ARCHIVOS_JOURNALEADOS:
        original = _leer_original(exe_dir / nombre)
        huella_original = AUSENTE if original is None else _sha256(original)
        huella_sembrada = _sha256(siembras[nombre]) if nombre in siembras else None
        # Toda siembra registra su huella, también si coincide con el original: sin ella, el camino del
        # operador adoptaba una edición hecha durante la espera y la recuperación la pisaba (review #1151).
        sembrado = huella_sembrada is not None
        archivos.append(
            ArchivoDelJournal(
                nombre=nombre,
                original=original,
                original_sha256=None if original is None else huella_original,
                esperados_sha256=(huella_sembrada,) if sembrado and huella_sembrada else (),
            )
        )
    propietario = duenio if duenio is not None else IdentidadDeProceso.actual()
    documento = DocumentoDeJournal(
        run_id=uuid.uuid4().hex,
        generacion=uuid.uuid4().hex,
        estado=_E.PREPARADO,
        maquina=identidad.maquina,
        instancia=identidad.instancia,
        directorio=absoluto,
        directorio_volumen=volumen,
        directorio_indice=indice,
        duenio_pid=propietario.pid,
        duenio_creado=propietario.creado,
        arranque_del_sistema=float(psutil.boot_time()),
        archivos=tuple(archivos),
    )
    almacen.asegurar_directorio()
    ruta = almacen.ruta_de(identidad.instancia)
    try:
        _escribir_documento(ruta, documento, exclusivo=True)
    except FileExistsError as exc:
        raise JournalOcupadoError(f"ya hay un journal pendiente para esta instancia: '{ruta}'") from exc
    _verificar_durable(almacen, ruta, documento)
    return TransaccionDeConfig(
        almacen=almacen,
        ruta=ruta,
        documento=documento,
        exe_dir=exe_dir,
        bytes_sembrados=bytes_sembrados,
        build_selection=build_selection,
    )


# ---------------------------------------------------------------------------
# Cuarentena persistente del recurso (PR 2c-1, C3: "responder no es soltar")
# ---------------------------------------------------------------------------


def poner_en_cuarentena(almacen: AlmacenDeJournal, *, run_id: str, motivo: str) -> None:
    """Escribe el marcador de cuarentena, durable, ANTES de responder al caller.

    Mientras exista, ninguna corrida nueva arranca y el reconciliador no restaura: un
    hilo de la corrida puede seguir escribiendo. Lo retira el propio hilo al terminar
    (con el resultado verificado contra el journal) o el operador con evidencia.
    """
    almacen.asegurar_directorio()
    contenido = {"recurso": "bodyslide-meshes", "run_id": run_id, "motivo": motivo, "creado": time.time()}
    destino = almacen.marcador_de_cuarentena
    temporal = destino.with_name(f".{destino.name}.{uuid.uuid4().hex}.tmp")
    _escribir_y_sincronizar(temporal, _serializar(contenido))
    _publicar_temporal(temporal, destino)
    logger.error("BodySlide: recurso bodyslide-meshes en cuarentena (corrida %s): %s", run_id, motivo)


def cuarentena_activa(almacen: AlmacenDeJournal) -> bool:
    return path_present(almacen.marcador_de_cuarentena)


def _run_id_de_la_cuarentena(almacen: AlmacenDeJournal) -> str | None:
    try:
        datos = json.loads(almacen.marcador_de_cuarentena.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    run_id = datos.get("run_id") if isinstance(datos, dict) else None
    return run_id if isinstance(run_id, str) else None


def _retirar_cuarentena(almacen: AlmacenDeJournal, *, solo_de: str | None = None) -> bool:
    """Retira el marcador. Con ``solo_de``, sólo si lo publicó ESA corrida (review CodeRabbit #1021)."""
    if solo_de is not None and _run_id_de_la_cuarentena(almacen) != solo_de:
        return False
    try:
        _retirar(almacen.marcador_de_cuarentena)
    except FileNotFoundError:
        return False
    return True


class TerminalidadNoRegistrableError(JournalError):
    """El operador pidió registrar la terminalidad y falta otra prueba: el journal queda intacto."""


class RestauracionNoAutorizableError(JournalError):
    """El operador pidió volver a los originales y falta una prueba: no se escribió nada."""


class SiembraColgadaError(JournalError):
    """El plazo de la siembra venció con el hilo vivo: hay cuarentena y no se lanza nada."""


class SiembraConPlazo:
    """Corre ``tx.sembrar`` en un hilo con plazo de RESPUESTA, sin soltar la mutación (C3).

    Un hilo de Python no se puede matar. Si el plazo vence (o el caller se cancela) con
    la siembra en vuelo, la siembra queda **abandonada**: se escribe la cuarentena
    ANTES de devolver el control y el propio hilo, al terminar, restaura con la
    transacción y retira la cuarentena sólo si la restauración quedó verificada. El
    candado garantiza el orden: o el hilo terminó antes de abandonar (y el caller sigue
    normalmente), o la cuarentena ya existe cuando el hilo mira si fue abandonado.
    """

    def __init__(self, tx: TransaccionDeConfig, *, plazo: float) -> None:
        self._tx = tx
        self._plazo = plazo
        self._candado = threading.Lock()
        self._terminado = threading.Event()
        self._abandonada = False
        self._error: BaseException | None = None
        self._aviso: Callable[[], None] | None = None

    @property
    def abandonada(self) -> bool:
        return self._abandonada

    def _hilo(self) -> None:
        try:
            self._tx.sembrar()
        except BaseException as exc:  # noqa: BLE001 — se re-eleva en el caller si no fue abandonada
            self._error = exc
        with self._candado:
            abandonada = self._abandonada
            self._terminado.set()
        aviso = self._aviso
        if aviso is not None:
            aviso()
        if abandonada:
            self._cerrar_abandonada()

    def _cerrar_abandonada(self) -> None:
        """Último escritor de la corrida abandonada: restaura y, si queda probado, levanta la cuarentena."""
        try:
            informe = self._tx.restaurar()
        except (JournalError, OSError):
            logger.exception("BodySlide: la siembra abandonada terminó pero no se pudo restaurar; sigue en cuarentena")
            return
        if informe.veredicto in {Veredicto.RESTAURADO, Veredicto.SIN_CAMBIOS}:
            _retirar_cuarentena(self._tx.almacen, solo_de=self._tx.run_id)
            logger.warning("BodySlide: la siembra abandonada terminó y se restauró; cuarentena retirada.")
        else:
            logger.error("BodySlide: la siembra abandonada terminó en %s; sigue en cuarentena", informe.veredicto.value)

    def _abandonar_si_sigue_viva(self, motivo: str) -> bool:
        with self._candado:
            if self._terminado.is_set():
                return False
            self._abandonada = True
            poner_en_cuarentena(self._tx.almacen, run_id=self._tx.run_id, motivo=motivo)
            return True

    async def ejecutar(self) -> None:
        """Vuelve con la siembra hecha (o su error); ``SiembraColgadaError`` si se abandonó por plazo.

        El plazo se mide en el event loop (review Codex #1021): esperarlo con
        ``to_thread`` lo hacía depender de que el executor compartido tuviera un worker
        libre. El abandono corre en un hilo PROPIO y se retiene hasta terminar aun ante
        cancelaciones repetidas: el caller nunca sale con la siembra viva y
        ``abandonada`` en falso.
        """
        loop = asyncio.get_running_loop()
        lista = asyncio.Event()

        def _avisar() -> None:
            with contextlib.suppress(RuntimeError):  # loop ya cerrado: la siembra se abandonó
                loop.call_soon_threadsafe(lista.set)

        self._aviso = _avisar
        hilo = threading.Thread(target=self._hilo, name="bodyslide-siembra", daemon=True)
        hilo.start()
        try:
            await asyncio.wait_for(lista.wait(), timeout=self._plazo)
            vencido = False
        except TimeoutError:
            vencido = True
        except asyncio.CancelledError:
            await _en_hilo_propio_hasta_terminal(
                self._abandonar_si_sigue_viva, "corrida cancelada con la siembra en vuelo"
            )
            raise
        if vencido and await _en_hilo_propio_hasta_terminal(
            self._abandonar_si_sigue_viva, f"la siembra superó el plazo de {self._plazo:g} s"
        ):
            raise SiembraColgadaError(
                f"La siembra de Config.xml superó el plazo de {self._plazo:g} s: el recurso bodyslide-meshes "
                "queda en cuarentena hasta que la escritura termine y se restaure, o el operador la libere."
            )
        if self._error is not None:
            raise self._error


async def _en_hilo_propio_hasta_terminal(funcion: Callable[[str], bool], argumento: str) -> bool:
    """Corre ``funcion`` en un hilo dedicado (no en el executor) y retiene al caller hasta que termina.

    Una cancelación (aun repetida) no suelta al caller antes de tiempo: se espera el
    resultado y recién después se propaga ``CancelledError``.
    """
    loop = asyncio.get_running_loop()
    futuro: asyncio.Future[bool] = loop.create_future()

    def _resolver(ok: bool, valor: object) -> None:
        if futuro.done():
            return
        if ok:
            futuro.set_result(bool(valor))
        else:
            assert isinstance(valor, BaseException)
            futuro.set_exception(valor)

    def _correr() -> None:
        try:
            resultado: tuple[bool, object] = (True, funcion(argumento))
        except BaseException as exc:  # noqa: BLE001 — viaja al caller por el futuro
            resultado = (False, exc)
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(_resolver, *resultado)

    threading.Thread(target=_correr, name="bodyslide-abandono", daemon=True).start()
    cancelado = False
    while not futuro.done():
        try:
            await asyncio.shield(futuro)
        except asyncio.CancelledError:
            if futuro.done():
                break
            cancelado = True
    resultado = futuro.result()
    if cancelado:
        raise asyncio.CancelledError
    return resultado


def liberar_cuarentena(almacen: AlmacenDeJournal, *, evidencia: str) -> bool:
    """Liberación MANUAL del operador. Exige evidencia escrita; queda en el log.

    Devuelve ``True`` si había cuarentena y se retiró. No toca la config ni el journal:
    el journal pendiente lo resuelve después el reconciliador con sus propias pruebas.
    """
    if not evidencia.strip():
        raise ValueError("liberar la cuarentena exige evidencia del operador")
    retirada = _retirar_cuarentena(almacen)
    if retirada:
        logger.critical("BodySlide: cuarentena de bodyslide-meshes liberada por el operador: %s", evidencia.strip())
    return retirada


# ---------------------------------------------------------------------------
# Recuperación (consumidor: ``rollback_reconciler.reconcile_bodyslide_config_journals``)
# ---------------------------------------------------------------------------


def _ruta_confiable(documento: DocumentoDeJournal, exe_dir: pathlib.Path) -> str | None:
    """``None`` si la carpeta configurada es FÍSICAMENTE la del journal; si no, el motivo."""
    try:
        absoluto, volumen, indice = _identidad_fisica(exe_dir)
    except (OSError, JournalError) as exc:
        return f"la carpeta configurada no es verificable ({exc})"
    if absoluto != documento.directorio:
        return "el journal apunta a otra carpeta que la configurada"
    if (volumen, indice) != (documento.directorio_volumen, documento.directorio_indice):
        return "la carpeta configurada no es la misma carpeta física que registró el journal"
    return None


def _hold(veredicto: Veredicto, ruta: pathlib.Path, detalle: str) -> InformeDeRecuperacion:
    logger.warning("BodySlide: journal '%s' en %s: %s", ruta.name, veredicto.value, detalle)
    return InformeDeRecuperacion(veredicto, ruta, detalle)


def _prueba_que_falta(
    documento: DocumentoDeJournal,
    *,
    almacen: AlmacenDeJournal,
    identidad_actual: IdentidadDeEjecucion | None,
    exe_dir: pathlib.Path,
    vivacidad: Callable[[int, float], OwnerLiveness],
    exigir_terminada: Callable[[], None] | None = None,
) -> tuple[Veredicto, str] | None:
    """La primera prueba que falta para tocar la config, o ``None`` si están todas menos los bytes.

    Una sola implementación para el reconciliador y para el operador que autoriza la restauración: el
    operador no puede saltearse una prueba que el arranque exige.

    ``exigir_terminada`` comprueba que de una corrida ``LANZADO`` no quede nada vivo, y levanta si queda. Va última a
    propósito: *con el dueño muerto nadie puede lanzar de nuevo, y recién ahí lo que no se ve abierto terminó*. Sin
    ella (el arranque, la CLI) ``LANZADO`` no se toca.
    """
    if (
        identidad_actual is None
        or not identidad_actual.maquina
        or (documento.maquina, documento.instancia) != (identidad_actual.maquina, identidad_actual.instancia)
    ):
        return Veredicto.HOLD_IDENTIDAD, "máquina o instancia distinta o desconocida"
    if cuarentena_activa(almacen):
        return Veredicto.HOLD_CUARENTENA, "el recurso bodyslide-meshes está en cuarentena"
    vida = vivacidad(documento.duenio_pid, documento.duenio_creado)
    if vida is OwnerLiveness.ALIVE:
        return Veredicto.HOLD_MUTACION_EN_VUELO, f"el dueño (pid {documento.duenio_pid}) sigue vivo"
    if vida is not OwnerLiveness.DEAD:
        return Veredicto.HOLD_TERMINALITY_UNKNOWN, "no se pudo determinar si el dueño terminó"
    motivo = _ruta_confiable(documento, exe_dir)
    if motivo is not None:
        return Veredicto.HOLD_RUTA_NO_CONFIABLE, motivo
    if documento.estado is _E.LANZADO:
        if exigir_terminada is None:
            return (
                Veredicto.HOLD_TERMINALITY_UNKNOWN,
                "la corrida pidió el spawn y no hay terminalidad registrada (el reinicio no alcanza)",
            )
        exigir_terminada()
    return None


def recuperar_journal(
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    identidad_actual: IdentidadDeEjecucion | None,
    exe_dir: pathlib.Path,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> InformeDeRecuperacion:
    """Recupera UN journal. Debe correr bajo el lock ``bodyslide-meshes`` (lo garantiza el consumidor)."""
    try:
        documento = almacen.leer(ruta)
    except FileNotFoundError:
        return InformeDeRecuperacion(Veredicto.SIN_JOURNAL, ruta)
    except JournalCorruptoError as exc:
        return _hold(Veredicto.HOLD_JOURNAL_CORRUPTO, ruta, str(exc))

    falta = _prueba_que_falta(
        documento, almacen=almacen, identidad_actual=identidad_actual, exe_dir=exe_dir, vivacidad=vivacidad
    )
    if falta is not None:
        veredicto, detalle = falta
        return _hold(veredicto, ruta, detalle)

    try:
        if documento.estado is _E.RESTAURADO:
            _cerrar(ruta, exe_dir)
            return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "ya estaba restaurado")
        informe, _ = _restaurar(almacen, ruta, documento, exe_dir)
    except JournalError as exc:
        return _hold(Veredicto.HOLD_JOURNAL_CORRUPTO, ruta, str(exc))
    except OSError as exc:
        return _hold(Veredicto.RESTORE_FAILED, ruta, f"no se pudo actualizar el journal ({exc})")
    if informe.veredicto in {Veredicto.RESTAURADO, Veredicto.SIN_CAMBIOS}:
        logger.info("BodySlide: journal '%s' recuperado (%s).", ruta.name, informe.veredicto.value)
    return informe


def registrar_terminalidad_por_operador(
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    identidad_actual: IdentidadDeEjecucion | None,
    exe_dir: pathlib.Path,
    evidencia: str,
    exigir_terminada: Callable[[], None],
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> DocumentoDeJournal:
    """Opción (a) del brief §13.6: el operador lleva un ``LANZADO`` a ``TERMINAL`` con evidencia escrita.

    Es la salida de un teardown fallido del broker. La evidencia del operador sustituye a la
    terminalidad que Sky-Claw no puede comprobar, **nunca** a las demás pruebas: journal íntegro,
    misma máquina e instancia, carpeta física idéntica, un dueño confirmado muerto (el operador
    cierra Sky-Claw antes, como con ``vfs-quarantine``) y ``exigir_terminada``, que levanta si algo
    de la corrida se ve vivo: lo escrito no puede contradecir lo que se está viendo.
    No restaura: lo hace el reconciliador en el próximo arranque, con sus propias pruebas.
    La ventana no pasa por acá: ver :func:`autorizar_restauracion_por_operador`.

    Raises:
        ValueError: sin evidencia escrita.
        FileNotFoundError: no hay journal.
        JournalCorruptoError: el journal no es legible o válido.
        TerminalidadNoRegistrableError: falta cualquier otra prueba; el journal no se toca.
    """
    if not evidencia.strip():
        raise ValueError("registrar la terminalidad exige evidencia del operador")
    documento = almacen.leer(ruta)
    if (
        identidad_actual is None
        or not identidad_actual.maquina
        or (documento.maquina, documento.instancia) != (identidad_actual.maquina, identidad_actual.instancia)
    ):
        raise TerminalidadNoRegistrableError("la máquina o la instancia no son las del journal, o son desconocidas")
    if documento.estado is not _E.LANZADO:
        raise TerminalidadNoRegistrableError(
            f"el journal está en {documento.estado.value}; el operador solo registra la terminalidad de LANZADO"
        )
    # Review CodeRabbit #1025: la evidencia del operador sustituye a la terminalidad de BodySlide, no a la
    # del dueño. Se exige DEAD, como ``recuperar_journal``; INDETERMINATE (p. ej. AccessDenied) no alcanza.
    vida = vivacidad(documento.duenio_pid, documento.duenio_creado)
    if vida is OwnerLiveness.ALIVE:
        raise TerminalidadNoRegistrableError(
            f"el dueño de la corrida (pid {documento.duenio_pid}) sigue vivo: cerrá Sky-Claw antes de registrar"
        )
    if vida is not OwnerLiveness.DEAD:
        raise TerminalidadNoRegistrableError(
            f"no se pudo confirmar que el dueño de la corrida (pid {documento.duenio_pid}) terminó "
            f"({vida.value}): cerrá Sky-Claw y volvé a intentar"
        )
    motivo = _ruta_confiable(documento, exe_dir)
    if motivo is not None:
        raise TerminalidadNoRegistrableError(motivo)
    exigir_terminada()
    nuevo = _transicionar(
        almacen,
        ruta,
        documento,
        _E.TERMINAL,
        archivos=_archivos_con_lo_observado(documento, exe_dir, conservar_sembrado=True),
    )
    logger.critical(
        "BodySlide: el operador registró la terminalidad de la corrida %s (LANZADO → TERMINAL): %s",
        documento.run_id,
        evidencia.strip(),
    )
    return nuevo


def _es_ajeno(archivo: ArchivoDelJournal, huella: str) -> bool:
    """El mismo criterio con el que ``_restaurar`` frena: ni el original ni un contenido esperado."""
    return huella != archivo.huella_original and huella not in archivo.esperados_sha256


def diagnosticar_pendiente(
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    maquina: str | None,
    exe_dir: pathlib.Path,
    exe: pathlib.Path | None = None,
) -> DiagnosticoDelPendiente:
    """Qué tiene que hacer el usuario para cerrar este journal. No escribe ni lanza.

    No mira al dueño: todas las salidas empiezan por cerrar Sky-Claw, y la acción que corresponda vuelve a
    exigir sus pruebas. ``REABRIR`` es la única que el reconciliador resuelve sin el usuario. ``exe`` es la
    instalación que nombran los comandos del texto.
    """
    diagnostico = _diagnosticar(ruta, almacen=almacen, maquina=maquina, exe_dir=exe_dir)
    return dataclasses.replace(diagnostico, exe=exe)


def _diagnosticar(
    ruta: pathlib.Path, *, almacen: AlmacenDeJournal, maquina: str | None, exe_dir: pathlib.Path
) -> DiagnosticoDelPendiente:
    try:
        documento = almacen.leer(ruta)
    except JournalCorruptoError as exc:
        return DiagnosticoDelPendiente(SalidaDelPendiente.PEDIR_AYUDA, str(exc))
    except OSError as exc:  # se cerró entretanto, o el disco no contestó: el arranque vuelve a mirar
        return DiagnosticoDelPendiente(SalidaDelPendiente.REABRIR, str(exc))
    if documento.maquina != maquina:
        return DiagnosticoDelPendiente(
            SalidaDelPendiente.PEDIR_AYUDA, "el journal es de otra máquina o no se la conoce"
        )
    motivo = _ruta_confiable(documento, exe_dir)
    if motivo is not None:
        return DiagnosticoDelPendiente(SalidaDelPendiente.PEDIR_AYUDA, motivo)
    if cuarentena_activa(almacen):
        return DiagnosticoDelPendiente(SalidaDelPendiente.LIBERAR_CUARENTENA)
    if documento.estado is _E.RESTAURADO:
        return DiagnosticoDelPendiente(SalidaDelPendiente.REABRIR)
    cortada = documento.estado is _E.LANZADO
    try:
        ajenos = [a.nombre for a in documento.archivos if _es_ajeno(a, _huella_actual(exe_dir / a.nombre))]
    except ArchivoDemasiadoGrandeError as exc:
        return DiagnosticoDelPendiente(SalidaDelPendiente.APARTAR_ARCHIVO, str(exc))
    except ModificacionConcurrenteError as exc:
        return DiagnosticoDelPendiente(SalidaDelPendiente.QUITAR_ENLACE, str(exc))
    except OSError as exc:  # con una corrida cortada, reabrir no alcanza
        salida = SalidaDelPendiente.CONFIRMAR_TERMINALIDAD if cortada else SalidaDelPendiente.REABRIR
        return DiagnosticoDelPendiente(salida, str(exc))
    if cortada:
        return DiagnosticoDelPendiente(SalidaDelPendiente.CONFIRMAR_TERMINALIDAD)
    if ajenos:
        return DiagnosticoDelPendiente(SalidaDelPendiente.RESTAURAR_ORIGINAL, ", ".join(ajenos))
    return DiagnosticoDelPendiente(SalidaDelPendiente.REABRIR)


def restauracion_disponible(
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    identidad_actual: IdentidadDeEjecucion | None,
    exe_dir: pathlib.Path,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> bool:
    """Si el journal y la config permiten que la ventana cierre este pendiente. No escribe ni autoriza.

    ``diagnosticar_pendiente`` no mira al dueño; esto sí, con la misma ``_prueba_que_falta`` que exige la acción. No
    mira qué hay abierto: es lo único que falta para ofrecer el botón, y lo mide el llamador para poder nombrarlo.
    """
    maquina = None if identidad_actual is None else identidad_actual.maquina
    diagnostico = _diagnosticar(ruta, almacen=almacen, maquina=maquina, exe_dir=exe_dir)
    if diagnostico.salida not in {SalidaDelPendiente.RESTAURAR_ORIGINAL, SalidaDelPendiente.CONFIRMAR_TERMINALIDAD}:
        return False
    try:
        documento = almacen.leer(ruta)
        for archivo in documento.archivos:  # la acción los copia: ilegibles ahora, el clic se rechazaría
            _huella_actual(exe_dir / archivo.nombre)
    except (JournalError, OSError):
        return False
    falta = _prueba_que_falta(
        documento,
        almacen=almacen,
        identidad_actual=identidad_actual,
        exe_dir=exe_dir,
        vivacidad=vivacidad,
        exigir_terminada=lambda: None,
    )
    return falta is None


def _guardar_copia(almacen: AlmacenDeJournal, contenidos: Mapping[str, bytes]) -> pathlib.Path:
    """Copia durable y releída, en una carpeta nueva: nunca pisa una copia anterior."""
    almacen.asegurar_directorio()
    raiz = almacen.directorio_de_copias
    raiz.mkdir(exist_ok=True)
    if _tipo_de_enlace(raiz) is not None or not raiz.is_dir():
        raise PrecondicionDelJournalError(f"la carpeta de copias '{raiz}' no es una carpeta propia")
    carpeta = raiz / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    carpeta.mkdir()
    for nombre, contenido in contenidos.items():
        _escribir_y_sincronizar(carpeta / nombre, contenido)
        if _contenido_actual(carpeta / nombre) != contenido:
            raise JournalError(f"la copia de '{nombre}' no quedó igual al original en '{carpeta}'")
    _fsync_directorio(carpeta)
    _fsync_directorio(raiz)
    return carpeta


def autorizar_restauracion_por_operador(
    ruta: pathlib.Path,
    *,
    almacen: AlmacenDeJournal,
    identidad_actual: IdentidadDeEjecucion | None,
    exe_dir: pathlib.Path,
    evidencia: str,
    exigir_terminada: Callable[[], None] | None = None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> RestauracionAutorizada:
    """Salida de ``CONCURRENT_MODIFICATION``: el operador acepta volver a los originales (2026-12-24).

    Orden: las mismas pruebas que el reconciliador, copia durable de todo lo que se va a reescribir y recién
    entonces los bytes COPIADOS pasan a ser esperados. No restaura: lo hace el reconciliador (en el próximo
    arranque, o en el acto si lo pidió la ventana), y si un archivo cambió después de la copia vuelve a frenar.
    Usa ``RESTAURACION_FALLIDA``
    («falta restaurar, con la terminalidad probada»), que ya se alcanza desde todo estado salvo ``LANZADO``:
    ni el schema ni las transiciones cambian.

    Con ``exigir_terminada`` también cierra una corrida cortada (2026-12-27): si no levanta, la terminalidad está
    comprobada y ``LANZADO`` pasa a ``TERMINAL`` en la MISMA escritura que autoriza los bytes copiados. Nadie vio qué
    dejó esa corrida, así que se copia todo lo que no sea el original, aunque nada sea ajeno. Sin ella, se rechaza.

    Raises:
        ValueError: sin evidencia escrita.
        FileNotFoundError: no hay journal.
        JournalError: falta una prueba, el journal es corrupto o la copia no se pudo verificar. El journal
            y la config quedan como estaban.
        TransicionSinConfirmarError: la autorización pudo quedar registrada; el mensaje dice dónde está la copia.
        OSError: el disco falló; ídem.
        Lo que levante ``exigir_terminada``, tal cual: algo sigue vivo, o no se pudo mirar; no se escribió nada.
    """
    if not evidencia.strip():
        raise ValueError("autorizar la restauración exige evidencia del operador")
    documento = almacen.leer(ruta)
    falta = _prueba_que_falta(
        documento,
        almacen=almacen,
        identidad_actual=identidad_actual,
        exe_dir=exe_dir,
        vivacidad=vivacidad,
        exigir_terminada=exigir_terminada,
    )
    if falta is not None:
        raise RestauracionNoAutorizableError(falta[1])
    if documento.estado is _E.RESTAURADO:
        return RestauracionAutorizada(documento.run_id)
    actuales = {a.nombre: _contenido_actual(exe_dir / a.nombre) for a in documento.archivos}
    ajenos = tuple(a.nombre for a in documento.archivos if _es_ajeno(a, _huella_de(actuales[a.nombre])))
    cortada = documento.estado is _E.LANZADO
    if not ajenos and not cortada:
        return RestauracionAutorizada(documento.run_id)

    a_copiar: dict[str, bytes] = {}
    archivos = []
    for archivo in documento.archivos:
        contenido = actuales[archivo.nombre]
        huella = _huella_de(contenido)
        if contenido is not None and huella != archivo.huella_original:
            a_copiar[archivo.nombre] = contenido
        if archivo.nombre in ajenos:
            # El tope es del schema: si no entran todos, se olvidan los más viejos (ya copiados o nuestros).
            esperados = (*archivo.esperados_sha256, huella)[-_MAX_ESPERADOS:]
            archivo = dataclasses.replace(archivo, esperados_sha256=esperados)
        archivos.append(archivo)
    copia = _guardar_copia(almacen, a_copiar) if a_copiar else None
    try:
        destino = _E.TERMINAL if cortada else _E.RESTAURACION_FALLIDA
        _transicionar(almacen, ruta, documento, destino, archivos=tuple(archivos))
    except TransicionSinConfirmarError as exc:
        if copia is None:
            raise
        raise TransicionSinConfirmarError(f"{exc}. La copia de la configuración actual quedó en '{copia}'") from exc
    logger.critical(
        "BodySlide: el operador autorizó volver a la config anterior a la corrida %s%s (cambió: %s; copia en '%s'): %s",
        documento.run_id,
        ", que se cortó y de la que no queda ningún proceso (LANZADO → TERMINAL)" if cortada else "",
        ", ".join(ajenos) or "nada",
        copia if copia is not None else "ninguna: no había archivos que copiar",
        evidencia.strip(),
    )
    return RestauracionAutorizada(documento.run_id, ajenos, copia, cambio=True)


def recuperar_todos(
    *,
    almacen: AlmacenDeJournal,
    identidad_actual: IdentidadDeEjecucion | None,
    exe_dir: pathlib.Path,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> tuple[InformeDeRecuperacion, ...]:
    """Recupera cada journal del almacén; los de otra instancia o máquina quedan en HOLD y se reportan."""
    return tuple(
        recuperar_journal(
            ruta, almacen=almacen, identidad_actual=identidad_actual, exe_dir=exe_dir, vivacidad=vivacidad
        )
        for ruta in almacen.listar()
    )
