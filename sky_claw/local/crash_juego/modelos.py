"""Lo que se puede afirmar de un crash de Skyrim después de leer su log, y los motivos por los que no se puede.

**El texto de estos modelos no es confiable.** Nombres de objetos, plugins, DLL y rutas salen tal cual del log, y cualquier mod
decide qué dicen. Acá quedan crudos porque la correlación con MO2 los compara letra por letra; quien los muestre o se los mande a un
LLM los pasa antes por ``sanitize_for_prompt``. ``LecturaDeCrash.detalle`` es la excepción: lo escribe Sky-Claw y no cita al log.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

__all__ = [
    "CrashLog",
    "DllDeSkse",
    "Excepcion",
    "LecturaDeCrash",
    "Logger",
    "Marco",
    "MotivoInconcluso",
    "ObjetoDelJuego",
    "OrigenDeObjeto",
    "PluginDelJuego",
    "PluginDeSkse",
    "RutaDeArchivo",
    "ScriptNombrado",
    "SesionDeSkse",
    "Sistema",
    "TextoDeLog",
]


class Logger(StrEnum):
    """Qué mod escribió el crash log."""

    CRASH_LOGGER = "crash_logger"
    TRAINWRECK = "trainwreck"
    NET_SCRIPT_FRAMEWORK = "net_script_framework"


class MotivoInconcluso(StrEnum):
    """Por qué no se puede diagnosticar. Conjunto cerrado: quien decide, decide sobre esto y no sobre el texto."""

    ILEGIBLE = "ilegible"  #: No existe, no es un archivo común o Windows no deja leerlo.
    VACIO = "vacio"
    DEMASIADO_GRANDE = "demasiado_grande"
    EN_ESCRITURA = "en_escritura"  #: Cambió mientras se leía.
    FORMATO_DESCONOCIDO = "formato_desconocido"
    TRUNCADO = "truncado"  #: Falta lo último que escribe el logger, o está incompleto.
    SIN_CRASH_LOG = "sin_crash_log"
    FECHA_DUDOSA = "fecha_dudosa"  #: No dice cuándo fue, o el archivo es de otro momento.
    SESION_ANTERIOR = "sesion_anterior"  #: Después de ese crash, Skyrim se volvió a abrir.
    PERFIL_ILEGIBLE = "perfil_ilegible"
    PERFIL_DISTINTO = "perfil_distinto"  #: El juego no tenía cargado lo mismo que está activado ahora.
    VARIOS_SOSPECHOSOS = "varios_sospechosos"
    SIN_SOSPECHOSO = "sin_sospechoso"


class OrigenDeObjeto(StrEnum):
    """En qué parte del log apareció un objeto del juego."""

    RELEVANTE = "relevante"  #: Lista corta que arma el propio logger.
    REGISTRO = "registro"
    PILA = "pila"


@dataclass(frozen=True, slots=True)
class TextoDeLog:
    """Un log leído entero, con lo necesario para identificarlo sin guardar la ruta (que lleva el usuario de Windows)."""

    nombre: str
    huella: str  #: SHA-256 de los bytes: identifica el crash aunque renombren el archivo.
    modificado_ns: int
    #: Un nulo adentro de una línea dice que ahí falta texto: es lo que deja un corte de luz donde no se llegó a escribir, y con lo que
    #: termina una línea que pasaba el tope de largo.
    lineas: tuple[str, ...]
    recortado: bool  #: A alguna línea le falta texto.


@dataclass(frozen=True, slots=True)
class Excepcion:
    linea: int
    nombre: str | None  #: ``EXCEPTION_ACCESS_VIOLATION``; ``None`` si el logger no lo dice (.NET Script Framework).
    direccion: int
    modulo: str | None  #: ``None`` si la dirección no cae en ningún módulo.
    offset: int | None

    @property
    def ubicacion(self) -> str | None:
        """``SkyrimSE.exe+D6DDDA``: junto con la versión del juego, es la firma del crash."""
        return None if self.modulo is None or self.offset is None else f"{self.modulo}+{self.offset:X}"


@dataclass(frozen=True, slots=True)
class Marco:
    """Un paso de la pila probable de llamadas."""

    linea: int
    modulo: str | None
    offset: int | None
    detalle: str  #: Lo que sigue en la línea: función, id de Address Library o instrucción.


@dataclass(frozen=True, slots=True)
class ObjetoDelJuego:
    """Un objeto del motor que estaba en juego al momento del crash, con sus apariciones sumadas.

    Una malla no tiene FormID: lleva el de su dueño, con la clase y los plugins de él.
    """

    linea: int  #: Primera aparición.
    origen: OrigenDeObjeto
    tipo: str
    nombre: str | None
    form_id: int | None
    tipo_de_form: str | None
    plugins: tuple[str, ...]  #: Del que crea el objeto al que gana. Si hay uno solo, es el único que nombra el log.
    repeticiones: int


@dataclass(frozen=True, slots=True)
class RutaDeArchivo:
    """Una malla, textura, animación o morph nombrado en la memoria del juego."""

    linea: int
    ruta: str  #: Minúsculas, con ``/`` y relativa a ``Data``.
    exacta: bool  #: Cuelga de ``meshes/`` o ``textures/``. Si no, es un pedazo y no alcanza para ubicar el archivo.
    repeticiones: int


@dataclass(frozen=True, slots=True)
class ScriptNombrado:
    """Un texto que estaba en la memoria mientras Skyrim cargaba scripts y puede ser el nombre de uno."""

    linea: int
    nombre: str  #: Sin extensión ni carpeta.
    es_seguro: bool  #: El log lo nombra con ``.psc`` o ``.pex``. Si no, puede ser cualquier palabra.


@dataclass(frozen=True, slots=True)
class DllDeSkse:
    nombre: str
    version: str | None


@dataclass(frozen=True, slots=True)
class PluginDelJuego:
    nombre: str
    indice: int  #: Posición entre los de su tipo: es lo que codifica un FormID.
    light: bool


@dataclass(frozen=True, slots=True)
class Sistema:
    ram_usada_gb: float | None
    ram_total_gb: float | None
    gpu: str | None


@dataclass(frozen=True, slots=True)
class CrashLog:
    nombre_de_archivo: str
    huella: str
    modificado_ns: int
    logger: Logger
    version_del_logger: str
    version_del_juego: str
    fecha: datetime | None  #: Sin zona horaria: ningún logger la declara.
    excepcion: Excepcion
    pila: tuple[Marco, ...]
    objetos: tuple[ObjetoDelJuego, ...]
    rutas: tuple[RutaDeArchivo, ...]
    scripts: tuple[ScriptNombrado, ...] | None  #: ``None`` si Skyrim no estaba cargando ninguno.
    dlls_de_skse: tuple[DllDeSkse, ...] | None  #: ``None`` si el log no las lista (.NET Script Framework).
    #: Lo que estaba cargado y, por orden, iría después de la última de ``dlls_de_skse``. Suele ser de Windows: si una es de un mod, a la
    #: lista le falta el final. Vacío si el log prueba de otra forma que está entero.
    sin_anotar: tuple[str, ...]
    #: ``None`` si el log no los lista (Trainwreck). Vacío es otra cosa: el juego se cerró antes de cargar ninguno.
    plugins: tuple[PluginDelJuego, ...] | None
    sistema: Sistema
    #: Quedó evidencia afuera, por tamaño, por estar rota o por no saber de quién era: que algo no figure no prueba que no estaba.
    recortado: bool


@dataclass(frozen=True, slots=True)
class LecturaDeCrash:
    """Con ``motivo`` no alcanza para diagnosticar; ``crash`` puede venir igual, como evidencia de lo que sí se leyó."""

    crash: CrashLog | None
    motivo: MotivoInconcluso | None = None
    detalle: str = ""


@dataclass(frozen=True, slots=True)
class PluginDeSkse:
    """Qué dijo SKSE de una DLL al arrancar."""

    linea: int
    dll: str
    #: SKSE la aceptó. ``False`` no alcanza para culparla: puede no ser un plugin de SKSE. Lo dice ``estado``.
    cargado: bool
    estado: str  #: La frase de SKSE sin traducir: es la que el usuario encuentra si la busca.


@dataclass(frozen=True, slots=True)
class SesionDeSkse:
    """La última corrida registrada en ``skse64.log``."""

    version_de_skse: str
    version_del_juego: str
    vr: bool
    inicio: datetime  #: UTC. Es la hora que SKSE escribe en la cabecera, no la fecha del archivo.
    plugins: tuple[PluginDeSkse, ...]
    #: A esta corrida puede faltarle texto, o tuvo un renglón que no se entendió: que una DLL no figure no prueba que no estaba.
    recortado: bool
