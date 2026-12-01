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
import json
import logging
import os
import pathlib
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


#: Versión del esquema CERRADO de ``d01_cutover.json``.
_VERSION_DECLARACION: Final[int] = 1
_CLAVES_DECLARACION: Final[frozenset[str]] = frozenset({"version", "raices"})
_REINTENTOS_DE_DECLARACION: Final[int] = 3


class DeclaracionInvalidaError(ValueError):
    """``d01_cutover.json`` existe y no cumple el esquema cerrado v1.

    No se interpreta como «sin raíces declaradas»: perder una raíz en silencio
    es justo el defecto que la declaración existe para evitar.
    """


def _archivo_de_declaracion() -> pathlib.Path:
    from sky_claw.config import SystemPaths

    return SystemPaths.cutover_declaration_file()


def leer_raices_declaradas() -> tuple[pathlib.Path, ...]:
    """Raíces legadas declaradas por el operador y persistidas entre arranques.

    Esquema cerrado v1: ``{"version": 1, "raices": ["<ruta absoluta>", ...]}``.
    Archivo ausente ⇒ ninguna raíz extra. **La ausencia de declaración no
    prueba una instalación nueva**: sólo dice que nadie declaró otras raíces;
    la precondición del cutover (conocer desde qué ``cwd`` se lanzó el binario
    viejo) la verifica el operador. Archivo presente e inválido ⇒
    :class:`DeclaracionInvalidaError` (el llamador bloquea).
    """
    archivo = _archivo_de_declaracion()
    try:
        texto = archivo.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ()
    except OSError as exc:
        raise DeclaracionInvalidaError(f"{archivo}: no se pudo leer ({exc})") from exc
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as exc:
        raise DeclaracionInvalidaError(f"{archivo}: JSON inválido ({exc})") from exc
    if not isinstance(datos, dict) or set(datos) != _CLAVES_DECLARACION:
        raise DeclaracionInvalidaError(f"{archivo}: se esperaban exactamente las claves {sorted(_CLAVES_DECLARACION)}")
    if datos["version"] != _VERSION_DECLARACION or isinstance(datos["version"], bool):
        raise DeclaracionInvalidaError(f"{archivo}: versión no soportada {datos['version']!r}")
    raices = datos["raices"]
    if not isinstance(raices, list) or not all(isinstance(r, str) and r for r in raices):
        raise DeclaracionInvalidaError(f"{archivo}: 'raices' debe ser una lista de rutas")
    rutas = tuple(pathlib.Path(r) for r in raices)
    relativas = [str(r) for r in rutas if not r.is_absolute()]
    if relativas:
        raise DeclaracionInvalidaError(f"{archivo}: rutas no absolutas {relativas}")
    return rutas


def _escribir_declaracion(raices: tuple[pathlib.Path, ...]) -> None:
    """Escritura atómica (temporal + ``os.replace`` en el mismo directorio).

    Un lector concurrente ve la declaración anterior completa o la nueva
    completa, nunca un JSON truncado.
    """
    archivo = _archivo_de_declaracion()
    archivo.parent.mkdir(parents=True, exist_ok=True)
    contenido = json.dumps({"version": _VERSION_DECLARACION, "raices": [str(r) for r in raices]}, indent=2)
    descriptor, temporal = tempfile.mkstemp(prefix=".d01_cutover.", suffix=".tmp", dir=archivo.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as salida:
            salida.write(contenido)
            salida.flush()
            os.fsync(salida.fileno())
        os.replace(temporal, archivo)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporal)
        raise


def declarar_raices_legadas(raices: tuple[pathlib.Path, ...]) -> tuple[pathlib.Path, ...]:
    """Agrega *raices* a la declaración persistida, sin perder las existentes.

    Operación EXPLÍCITA del operador (paso 2 del protocolo). Une con lo ya
    declarado, normaliza a absolutas y verifica después de escribir que todas
    las raíces pedidas quedaron: si un escritor concurrente reemplazó el
    archivo entre la lectura y el ``os.replace``, se reintenta la unión; si no
    se consigue, se lanza en vez de dar por declarada una raíz que no lo está.
    Una declaración existente inválida se propaga: no se sobrescribe a ciegas.
    """
    pedidas = tuple(r if r.is_absolute() else pathlib.Path.cwd() / r for r in map(pathlib.Path, raices))
    for _ in range(_REINTENTOS_DE_DECLARACION):
        actuales = leer_raices_declaradas()
        union = actuales + tuple(r for r in pedidas if r not in actuales)
        _escribir_declaracion(union)
        persistidas = leer_raices_declaradas()
        if all(r in persistidas for r in pedidas):
            return persistidas
    raise OSError("no se pudo persistir la declaración de raíces legadas (escritor concurrente)")


def evaluar_admision(raices: tuple[pathlib.Path, ...] | None = None) -> AdmisionCutover:
    """Inventaría el estado legado y decide si el arranque puede mutar.

    ``raices=None`` usa las raíces conocidas: la del ``cwd`` (``SystemPaths``)
    MÁS las declaradas en ``d01_cutover.json``, deduplicadas por identidad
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
