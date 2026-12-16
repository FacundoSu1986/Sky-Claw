"""Versión de Pandora atestiguada desde su ``VERSIONINFO``, contra una lista verificada en rig.

Por qué: el comportamiento que Sky-Claw controla depende de la versión. Pandora
5.0.0-beta ignora ``--tesv``/``--output`` y obedece el ``Settings.json`` junto a su
ejecutable; si la carpeta de salida no existe, escribe en la de datos y borra lo
listado en su ``PreviousOutput.txt`` (rig del 15/12/2026, donde dañó el sandbox de
otro proyecto). El runner fija, verifica y restaura ese archivo, pero eso sólo
protege a una versión que lo lea. Una versión que guarde su configuración en otro
lado escribiría fuera de lo que Sky-Claw aparta y restaura.

Contrato fail-closed: sólo corre una versión de :data:`VERSIONES_VERIFICADAS`.
Cualquier otra, o un binario sin versión legible, no se lanza. Se lee el recurso
(no se ejecuta Pandora) con el mismo parser que atestigua ``LOOT.exe``.

Límite conocido: se compara ``FILEVERSION``. Pandora 5.0.0-beta declara
``5.0.0.0`` y deja ``PRODUCTVERSION`` en ``0.0.0.0``; la etiqueta ``-beta`` sólo
está en la tabla de textos. Una 5.0.0 final con el mismo ``FILEVERSION`` pasaría
como verificada.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sky_claw.local.loot.binary_version import PeVersionError, leer_versiones_fijas

if TYPE_CHECKING:
    import pathlib

Version4 = tuple[int, int, int, int]

#: ``FILEVERSION`` → qué se verificó y dónde. Agregar una entrada exige correr la
#: versión en el rig (``docs/operations/pandora_smoke_rig.md``); el test que congela
#: este dict lo recuerda.
VERSIONES_VERIFICADAS: Final[dict[Version4, str]] = {
    (5, 0, 0, 0): "5.0.0-beta (sha 1f26bbc2), rig del 15-16/12/2026",
}

#: Techo de lectura: el ejecutable medido pesa ~120 MB (app .NET autocontenida).
_TAMANO_MAXIMO: Final[int] = 512 * 1024 * 1024


class PandoraVersionNoVerificadaError(RuntimeError):
    """La versión de Pandora no está verificada o no se pudo leer: no se lanza."""


def _texto(version: Version4) -> str:
    return ".".join(str(parte) for parte in version)


def atestiguar_version_de_pandora(exe: pathlib.Path) -> Version4:
    """Devuelve el ``FILEVERSION`` del ejecutable si está verificado.

    Raises:
        PandoraVersionNoVerificadaError: no se pudo leer, no es un PE con un único
            ``VERSIONINFO`` válido, o la versión no está en la lista.
    """
    verificadas = ", ".join(_texto(v) for v in VERSIONES_VERIFICADAS)
    try:
        if exe.stat().st_size > _TAMANO_MAXIMO:
            raise PandoraVersionNoVerificadaError(f"{exe} excede {_TAMANO_MAXIMO} bytes: no es un Pandora plausible.")
        data = exe.read_bytes()
    except OSError as exc:
        raise PandoraVersionNoVerificadaError(f"No se pudo leer {exe} para conocer su versión: {exc}") from exc
    try:
        file_version, _ = leer_versiones_fijas(data)
    except PeVersionError as exc:
        raise PandoraVersionNoVerificadaError(
            f"No se pudo leer la versión de {exe} ({exc}). Sky-Claw sólo corre versiones de Pandora "
            f"verificadas ({verificadas}); no se lanza."
        ) from None
    if file_version not in VERSIONES_VERIFICADAS:
        raise PandoraVersionNoVerificadaError(
            f"Pandora {_texto(file_version)} no está verificada (verificadas: {verificadas}). Otra versión puede "
            "escribir y borrar archivos fuera de la carpeta que Sky-Claw protege, así que no se lanza. "
            "Instalá una versión verificada o pedí que se verifique esta en el rig."
        )
    return file_version
