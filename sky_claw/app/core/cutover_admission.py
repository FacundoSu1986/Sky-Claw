"""Admisión de arranque del cutover de base de coordinación (D-01 / F3).

Qué garantiza
-------------
Un ÚNICO punto de decisión, ejecutado antes de que el arranque construya nada
que pueda mutar estado protegido: ``locks.db``, ``journal.db``, ``snapshots/``.

Si el inventario del estado legado no es admisible —base ilegible, sin permiso,
operación no terminal, o falla del propio inventario— el arranque **no levanta
las superficies mutantes**. Fail-closed: ante incertidumbre no se escribe.

Por qué un punto y no varios
----------------------------
Las superficies que pueden mutar (GUI, CLI interactivo, oneshot, agente
LLM/API, Telegram, Supervisor) no comparten hoy un constructor: el Supervisor
construye sus propios componentes de rollback en ``__init__``. Lo que sí
comparten es el ciclo de arranque. Poner la compuerta en el ciclo de arranque
—y no en cada superficie— evita el defecto dominante del repo: arreglar una
superficie y olvidar los hermanos.

Qué NO garantiza
----------------
Un binario ANTERIOR que no conozca esta compuerta no puede ser excluido por
ella. La exclusión real entre un proceso viejo y uno nuevo la da la base
compartida (``locks.db``) sólo si ambos la usan; un binario viejo abre
``.skyclaw_backups/`` y por lo tanto **no** queda excluido. El cutover es en
frío y lo garantiza el procedimiento del operador, no este módulo. Se declara
explícitamente para no prometer una garantía que el código no puede dar.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import pathlib
import re
import tempfile
from dataclasses import dataclass, replace
from typing import Final

from sky_claw.app.core.legacy_state import (
    InventarioLegado,
    inventariar_estado_legado,
)

logger = logging.getLogger(__name__)

#: Código de motivo único: el estado legado no permite avanzar.
MOTIVO_ESTADO_LEGADO_NO_ADMISIBLE: Final[str] = "ESTADO_LEGADO_NO_ADMISIBLE"


class CutoverNoAdmisibleError(RuntimeError):
    """El arranque no puede continuar sin arriesgar estado protegido.

    Se levanta ANTES de construir superficies mutantes. El operador recibe los
    motivos concretos; el programa no adivina ni repara.
    """

    def __init__(self, motivo: str, bloqueos: tuple[str, ...]) -> None:
        self.motivo = motivo
        self.bloqueos = bloqueos
        detalle = "; ".join(bloqueos) if bloqueos else "(sin detalle)"
        super().__init__(f"Cutover de base no admisible [{motivo}]: {detalle}")


@dataclass(frozen=True)
class AdmisionCutover:
    """Resultado de la admisión. ``inventario`` es evidencia, no adorno."""

    admissible: bool
    inventario: InventarioLegado
    motivo: str = ""

    def exigir(self) -> None:
        """Lanza ``CutoverNoAdmisibleError`` si la admisión falló."""
        if not self.admissible:
            raise CutoverNoAdmisibleError(self.motivo, self.inventario.bloqueos)


#: Versión del esquema CERRADO de cada archivo de declaración.
_VERSION_DECLARACION: Final[int] = 1
_CLAVES_DECLARACION: Final[frozenset[str]] = frozenset({"version", "raiz"})
#: ``<sha256 hex>.json``: el nombre ES la huella de la raíz que contiene.
_PATRON_NOMBRE: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}\.json$")
#: Temporales de una escritura en curso o interrumpida (se ignoran al leer).
_PREFIJO_TEMPORAL: Final[str] = ".tmp-"


class DeclaracionInvalidaError(ValueError):
    """La declaración de raíces existe y no cumple el esquema cerrado v1.

    No se interpreta como «sin raíces declaradas»: perder una raíz en silencio
    es justo el defecto que la declaración existe para evitar.
    """


def _directorio_de_declaracion() -> pathlib.Path:
    from sky_claw.config import SystemPaths

    return SystemPaths.cutover_declaration_dir()


_DOMINIO_HUELLA = b"sky-claw/d01-declaracion/v2\0"


def _huella(raiz: pathlib.Path) -> str:
    """Nombre del archivo de declaración de *raiz*: la ruta EXACTA, sin ``normcase``.

    En Windows ``normcase`` pasa a minúsculas, y en un directorio NTFS sensible a
    mayúsculas ``Foo`` y ``foo`` son raíces distintas: con ``normcase`` comparten
    archivo y declarar una reemplaza a la otra (rig D-01, R2c). Dos grafías de la
    MISMA raíz dan dos archivos; la deduplicación por identidad física
    (``SystemPaths.legacy_staging_roots_declaradas``) las une al inventariar.
    ``surrogateescape``: una ruta POSIX con bytes no UTF-8 se identifica por sus bytes.

    El prefijo de dominio separa este espacio de nombres del legado: sin él, el
    nombre legado de ``Foo`` (huella de ``foo`` en minúsculas) sería el nombre
    nuevo de ``foo``, y declarar ``foo`` reemplazaría la declaración de ``Foo``.
    """
    return hashlib.sha256(_DOMINIO_HUELLA + str(raiz).encode("utf-8", errors="surrogateescape")).hexdigest()


def _huella_legada(raiz: pathlib.Path) -> str:
    """Nombre con ``normcase`` que escribió la primera versión de D-01 (ffcaafc2).

    Sólo se ACEPTA al leer, para que una declaración ya hecha no bloquee el
    arranque; nunca se escribe.
    """
    return hashlib.sha256(os.path.normcase(str(raiz)).encode("utf-8", errors="surrogateescape")).hexdigest()


def _leer_archivo(archivo: pathlib.Path) -> pathlib.Path:
    try:
        datos = json.loads(archivo.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeclaracionInvalidaError(f"{archivo}: ilegible ({exc})") from exc
    if not isinstance(datos, dict) or set(datos) != _CLAVES_DECLARACION:
        raise DeclaracionInvalidaError(f"{archivo}: se esperaban exactamente las claves {sorted(_CLAVES_DECLARACION)}")
    version = datos["version"]
    if isinstance(version, bool) or version != _VERSION_DECLARACION:
        raise DeclaracionInvalidaError(f"{archivo}: versión no soportada {version!r}")
    texto = datos["raiz"]
    if not isinstance(texto, str) or not texto:
        raise DeclaracionInvalidaError(f"{archivo}: 'raiz' debe ser una ruta")
    raiz = pathlib.Path(texto)
    if not raiz.is_absolute():
        raise DeclaracionInvalidaError(f"{archivo}: ruta no absoluta {texto!r}")
    if archivo.name not in {f"{_huella(raiz)}.json", f"{_huella_legada(raiz)}.json"}:
        raise DeclaracionInvalidaError(f"{archivo}: el nombre no corresponde a la raíz {texto!r}")
    return raiz


def leer_raices_declaradas() -> tuple[pathlib.Path, ...]:
    """Raíces legadas declaradas por el operador y persistidas entre arranques.

    Un archivo por raíz en ``d01_cutover/`` con esquema cerrado v1
    (``{"version": 1, "raiz": "<ruta absoluta>"}``) y nombre ``<huella>.json``.
    Directorio ausente ⇒ ninguna raíz extra. **La ausencia de declaración no
    prueba una instalación nueva**: sólo dice que nadie declaró otras raíces;
    la precondición del cutover (conocer desde qué ``cwd`` se lanzó el binario
    viejo) la verifica el operador. Cualquier archivo inválido o ajeno ⇒
    :class:`DeclaracionInvalidaError` (el llamador bloquea).
    """
    directorio = _directorio_de_declaracion()
    try:
        entradas = sorted(directorio.iterdir())
    except FileNotFoundError:
        return ()
    except OSError as exc:
        raise DeclaracionInvalidaError(f"{directorio}: no se pudo listar ({exc})") from exc
    raices: list[pathlib.Path] = []
    for entrada in entradas:
        if entrada.name.startswith(_PREFIJO_TEMPORAL):
            continue
        if not _PATRON_NOMBRE.match(entrada.name) or not entrada.is_file():
            raise DeclaracionInvalidaError(f"{entrada}: entrada ajena a la declaración")
        raices.append(_leer_archivo(entrada))
    return tuple(raices)


def declarar_raices_legadas(raices: tuple[pathlib.Path, ...]) -> tuple[pathlib.Path, ...]:
    """Agrega *raices* a la declaración persistida, sin tocar las existentes.

    Operación EXPLÍCITA del operador (paso 2 del protocolo). Cada raíz es un
    archivo propio (temporal + ``os.replace`` sobre ``<huella>.json``): no hay
    lectura-modificación-escritura, así que dos declaraciones concurrentes no
    pueden perder una raíz, y repetir una declaración la deja idéntica. Una
    declaración existente inválida se propaga: no se sobrescribe a ciegas.
    """
    directorio = _directorio_de_declaracion()
    directorio.mkdir(parents=True, exist_ok=True)
    leer_raices_declaradas()  # fail-closed: no se agrega sobre una declaración rota
    for cruda in raices:
        raiz = pathlib.Path(cruda)
        if not raiz.is_absolute():
            raiz = pathlib.Path.cwd() / raiz
        contenido = json.dumps({"version": _VERSION_DECLARACION, "raiz": str(raiz)}, indent=2)
        descriptor, temporal = tempfile.mkstemp(prefix=_PREFIJO_TEMPORAL, suffix=".json", dir=directorio)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as salida:
                salida.write(contenido)
                salida.flush()
                os.fsync(salida.fileno())
            os.replace(temporal, directorio / f"{_huella(raiz)}.json")
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporal)
            raise
    return leer_raices_declaradas()


def evaluar_admision(raices: tuple[pathlib.Path, ...] | None = None) -> AdmisionCutover:
    """Inventaría el estado legado y decide si el arranque puede mutar.

    ``raices=None`` usa las raíces conocidas: la del ``cwd`` (``SystemPaths``)
    MÁS las declaradas en ``d01_cutover/``, deduplicadas por identidad
    física. Una declaración inválida bloquea (fail-closed). Es inyectable para
    tests y para el rig; el valor por defecto NO descubre rutas por su cuenta
    (no se promete descubrimiento universal).
    """
    errores_de_declaracion: tuple[str, ...] = ()
    if raices is None:
        from sky_claw.config import SystemPaths

        try:
            declaradas = leer_raices_declaradas()
        except DeclaracionInvalidaError as exc:
            declaradas = ()
            errores_de_declaracion = (str(exc),)
        raices = SystemPaths.legacy_staging_roots_declaradas(declaradas)

    inventario = inventariar_estado_legado(raices)
    if errores_de_declaracion:
        inventario = replace(inventario, errores=errores_de_declaracion + inventario.errores)
    if inventario.admisible:
        logger.info(
            "Cutover D-01 admitido",
            extra={
                "raices": len(inventario.raices),
                "hay_estado_legado": inventario.hay_estado_legado,
            },
        )
        return AdmisionCutover(admissible=True, inventario=inventario)

    for motivo in inventario.bloqueos:
        logger.error("Cutover D-01 bloqueado: %s", motivo)
    return AdmisionCutover(
        admissible=False,
        inventario=inventario,
        motivo=MOTIVO_ESTADO_LEGADO_NO_ADMISIBLE,
    )
