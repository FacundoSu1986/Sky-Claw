"""Qué se contesta sobre un crash. Es el mismo contrato para la GUI y para el agente.

**El texto no es confiable**: lleva nombres que eligieron los mods. Quien se lo mande a un LLM lo pasa antes por ``sanitize_for_prompt``.
No lleva rutas del disco, que traen el usuario de Windows.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from sky_claw.local.crash_juego.modelos import Logger, MotivoInconcluso

__all__ = [
    "CausaDeCrash",
    "Confianza",
    "DatosDelCrash",
    "DiagnosticoDeCrash",
    "Evidencia",
    "Fuente",
    "Lugar",
    "OtroCrash",
    "Sospechoso",
]


class Confianza(StrEnum):
    HIGH = "HIGH"  #: Hay además una prueba en el disco que no depende del log. Todavía ninguna regla llega.
    MEDIUM = "MEDIUM"  #: El log dice dónde falló, y eso es de uno solo.
    LOW = "LOW"  #: Es una pista: pudo estar de paso.
    INCONCLUSIVE = "INCONCLUSIVE"  #: No se señala a nadie.


class CausaDeCrash(StrEnum):
    DLL_DE_UN_MOD = "dll_de_un_mod"  #: Falló adentro de ella.
    FUERA_DE_LOS_MODS = "fuera_de_los_mods"  #: Falló algo que no está en ningún mod: Windows, el driver de video o ENB.
    MEMORIA = "memoria"
    MOD_EN_LA_PILA = "mod_en_la_pila"  #: Falló el juego o Windows mientras trabajaba una DLL de ese mod.
    SCRIPT = "script"  #: Falló el juego o Windows mientras cargaba un script de ese mod.
    EN_USO = "en_uso"  #: Falló el juego mientras usaba algo de ese mod.


class Lugar(StrEnum):
    """Dónde está el archivo de un sospechoso."""

    MOD = "mod"
    OVERWRITE = "overwrite"
    JUEGO = "juego"
    DESCONOCIDO = "desconocido"


class Fuente(StrEnum):
    CRASH_LOG = "crash_log"
    SKSE_LOG = "skse64_log"
    PERFIL = "perfil_mo2"


class _Modelo(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Sospechoso(_Modelo):
    nombre: str  #: DLL, plugin o archivo, como lo nombra el log.
    mod: str | None  #: Solo si está en un mod.
    lugar: Lugar
    #: Otros mods activados que traen el mismo archivo: si se apaga el primero, el juego pasa a usar el siguiente.
    tambien_en: tuple[str, ...] = ()


class Evidencia(_Modelo):
    fuente: Fuente
    texto: str
    linea: int | None = None  #: Del crash log, para poder ir a verla.


class DatosDelCrash(_Modelo):
    id: str
    archivo: str
    fecha: datetime | None  #: Hora local de quien jugaba.
    logger: Logger
    version_del_juego: str
    excepcion: str | None
    donde: str | None  #: ``SkyrimSE.exe+D6DDDA``. ``None`` si falló fuera de todo módulo.
    repeticiones: int  #: Cuántos de los últimos crash logs fallaron en el mismo lugar, con este incluido.


class OtroCrash(_Modelo):
    id: str
    fecha: datetime | None
    donde: str | None


class DiagnosticoDeCrash(_Modelo):
    """No poder decir quién fue también es una respuesta: ``success`` es ``False`` solo si no se pudo hacer lo que se pidió."""

    success: bool = True
    message: str = ""  #: Vacío en éxito.
    confianza: Confianza
    causa: CausaDeCrash | None = None
    motivo: MotivoInconcluso | None = None
    resumen: str
    guia: tuple[str, ...]
    crash: DatosDelCrash | None = None
    #: Uno solo si hay causa. Con ``VARIOS_SOSPECHOSOS``, los que empatan.
    sospechosos: tuple[Sospechoso, ...] = ()
    evidencia: tuple[Evidencia, ...] = ()
    otros_crashes: tuple[OtroCrash, ...] = ()

    @model_validator(mode="after")
    def _no_se_contradice(self) -> Self:
        inconcluso = self.confianza is Confianza.INCONCLUSIVE
        if inconcluso is (self.motivo is None) or inconcluso is not (self.causa is None):
            raise ValueError("un diagnóstico tiene causa o, si es INCONCLUSIVE, motivo: nunca los dos ni ninguno")
        if self.success is not (self.message == ""):
            raise ValueError("el mensaje es para cuando no se pudo hacer lo que se pidió")
        return self

    def con(self, **cambios: object) -> Self:
        """Una copia con *cambios*, validada: ``model_copy`` no valida, y se podría contradecir."""
        return self.model_validate({**dict(self), **cambios})
