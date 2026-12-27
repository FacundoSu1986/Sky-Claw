"""Pandora Behavior Engine Runner for Sky-Claw.

Implements M-02 Pandora Runner specifications.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sky_claw.app.db.rollback_veto import exception_forbids_rollback
from sky_claw.local.tools._dir_rollback import mutar_hasta_terminal
from sky_claw.local.tools._process import run_capture
from sky_claw.local.tools.output_targets import pandora_output_target
from sky_claw.local.tools.pandora_lanzador import PedidoDePandora, argv_de_pandora
from sky_claw.local.tools.pandora_settings import (
    NOMBRE_DE_SETTINGS,
    PandoraSettingsError,
    fijar_rutas_de_pandora,
    misma_ruta,
    restaurar_settings,
    salida_que_usara_pandora,
)

if TYPE_CHECKING:
    import pathlib
    from typing import IO

    from sky_claw.local.tools.pandora_lanzador import LanzadorDePandora
    from sky_claw.local.tools.pandora_settings import SettingsPrevios

logger = logging.getLogger(__name__)

#: Veto de la restauración de ``Settings.json``, fijado por ``PandoraPipelineService``
#: alrededor de la corrida: devuelve False si se perdió la lease del lock. Va por
#: ContextVar y no por parámetro para no cambiar la firma de ``run_pandora``, que
#: implementan los runners inyectados. Sin servicio (None) siempre restaura.
VETO_DE_RESTAURAR_SETTINGS: ContextVar[Callable[[], bool] | None] = ContextVar(
    "veto_de_restaurar_settings_de_pandora", default=None
)

#: Sufijo de la copia que se guarda junto al ``Settings.json`` cuando no se pudo
#: devolver a su estado previo: sin ella, los bytes originales sólo vivían en memoria.
SUFIJO_DE_COPIA_DEL_ORIGINAL = ".antes-de-sky-claw"
_MAX_COPIAS_DEL_ORIGINAL = 100


def _crear_salida(ruta: pathlib.Path) -> None:
    ruta.mkdir(exist_ok=True)


def _guardar_original(previos: SettingsPrevios) -> str:
    """Deja el ``Settings.json`` original junto al actual; devuelve qué pasó, para el aviso."""
    if previos.contenido is None:
        return f"Antes de la corrida no existía: se puede borrar {previos.ruta}."
    # Creación exclusiva y un nombre nuevo por copia: con la TX pendiente, la corrida
    # siguiente toma como "previo" el archivo ya fijado, y si su restauración también
    # falla no puede pisar la copia que guarda los bytes del usuario. ``x`` además
    # falla ante un enlace existente en vez de escribir en su destino (CodeRabbit #1215).
    base = previos.ruta.with_name(previos.ruta.name + SUFIJO_DE_COPIA_DEL_ORIGINAL)
    ultimo_error: OSError | None = None
    for intento in range(_MAX_COPIAS_DEL_ORIGINAL):
        copia = base if intento == 0 else base.with_name(f"{base.name}.{intento}")
        try:
            with copia.open("xb") as destino:
                destino.write(previos.contenido)
        except FileExistsError:
            continue
        except OSError as exc:
            ultimo_error = exc
            break
        return f"El original quedó guardado en {copia}."
    logger.error("[M-02] No se pudo guardar una copia del original junto a '%s': %s", previos.ruta, ultimo_error)
    causa = ultimo_error if ultimo_error is not None else f"ya hay {_MAX_COPIAS_DEL_ORIGINAL} copias"
    return f"Tampoco se pudo guardar una copia del original junto a {previos.ruta}: {causa}."


#: Nombre del log que Pandora emite (README de
#: ``Monitor221hz/Pandora-Behaviour-Engine-Plus``, sección de logging).
#:
#: Ubicación verificada en el rig del 15/12/2026 (Pandora 5.0.0-beta): va a la
#: carpeta de salida efectiva (``outputPath`` de su ``Settings.json``, que el
#: runner fija en ``Pandora_Output``). Se sigue sondeando también junto al
#: ejecutable, la convención de otras herramientas, por si otra versión lo deja
#: ahí: un log que no aparece deja el veredicto en el exit code, nunca en rojo.
NOMBRE_DEL_LOG_DE_PANDORA = "Engine.log"

#: Severidades que invalidan la corrida. Verificado contra el README: ``ERROR`` es
#: *"prevented engine from completing work"* y ``FATAL`` *"complete engine
#: failure"*. La lectura más literal de ``ERROR`` —"impidió que ESTE trabajo se
#: completara"— es justamente la reversión de un nodo inválido: el motor no
#: completó ESE nodo (lo revirtió) aunque siguió con el resto. Bajo esa lectura,
#: el escenario que motiva este módulo (mods de animación descartados en
#: silencio) ya cae en ``ERROR`` y ``_SEVERIDADES_QUE_FALLAN`` lo cubre.
#:
#: **La severidad EXACTA de la reversión no está verificada contra un rig
#: real.** No hay cita del README que la nombre explícitamente (a diferencia de
#: ``ERROR``/``FATAL``, que sí citan su propia definición) — es la lectura más
#: literal, no un hecho confirmado. ``WARN`` (*"unexpected condition, potential
#: issue"*) queda AFUERA a propósito: si la reversión resultara loguearse como
#: ``WARN`` en vez de ``ERROR``, este veredicto NO cerraría el escenario que lo
#: motiva y ``_SEVERIDADES_QUE_FALLAN`` necesitaría crecer (hallazgo qodo, PR
#: #439; el smoke pendiente de rig real, U-04, es lo único que puede confirmar
#: cuál de las dos lecturas es la correcta — ver ``docs/pending_ooda_status.md``).
#: Hasta entonces, WARN se cuenta y se surface, no decide: hacerla fallar sin
#: verificación convertiría corridas sanas en falsos rojos, que es tan malo como
#: el falso verde que este módulo cierra.
_SEVERIDADES_QUE_FALLAN = ("ERROR", "FATAL")

#: ``[Severity]: [Component] > [Data] > [Operation] > [Input] > [Status]``. Los
#: corchetes del README son marcadores de campo, así que no está verificado si la
#: línea real sale ``ERROR:`` o ``[ERROR]:``; se aceptan ambas. Anclado al
#: principio de línea para no matchear la palabra dentro de un mensaje.
_PATRON_DE_SEVERIDAD = re.compile(
    r"^[ \t]*\[?(INFO|WARN|ERROR|FATAL)\]?[ \t]*:[ \t]*(.*)$",
    re.MULTILINE,
)

#: Tope de líneas conservadas por categoría. El texto termina en el prompt de un
#: LLM y en la UI; un log de miles de nodos fallados no aporta más que los
#: primeros.
_MAX_LINEAS_REPORTADAS = 20

#: Cuánto de la cola cruda del log se adjunta cuando no hay severidades parseadas.
#: Igual que el tope de líneas: ese texto termina en el prompt de un LLM.
_MAX_BYTES_DE_COLA = 2000

#: Tamaño de cada lectura del tramo apendeado. Ya NO es un techo de CUÁNTO se
#: escanea —eso era el bug (hallazgo qodo, PR #439): un ``read()`` único
#: acotado a 8 MiB desde la marca sólo veía el PRIMER tramo del apéndice, así
#: que un run que logueara más de 8 MiB de ``INFO``/``WARN`` antes de un
#: ``ERROR`` final lo perdía en silencio — el mismo falso verde que este
#: módulo existe para cerrar. Ahora el tramo completo, desde la marca hasta el
#: tamaño actual, se recorre entero sin importar qué tan grande sea, en
#: bloques de este tamaño para no cargarlo todo en memoria dentro de un hilo
#: del pool. Sólo el RESULTADO retenido queda acotado (``_MAX_LINEAS_REPORTADAS``/
#: ``_MAX_BYTES_DE_COLA`` de arriba) — cortar la ENTRADA era lo que producía el
#: hueco; cortar la SALIDA es una decisión de cuánto mostrar, no de qué se ve.
_TAMANO_DE_BLOQUE = 1024 * 1024

#: Techo defensivo de una "línea" sin salto de línea antes de descartarla del
#: escaneo. No es una regla de negocio sobre el formato de Pandora: protege
#: contra un archivo sin ``\n`` (binario, corrupto) que haría crecer el buffer
#: de línea pendiente sin cota mientras se recorre el tramo entero.
_MAX_BYTES_DE_LINEA_PENDIENTE = 4 * 1024 * 1024


class PandoraExecutionError(Exception):
    pass


class PandoraTimeoutError(PandoraExecutionError):
    """Elevada cuando Pandora excede su timeout (U-10).

    Dedicada (en vez de un ``PandoraResult`` con ``success=False``) para que el
    timeout se PROPAGUE por el context manager del lock/rollback en lugar de salir
    limpio: prerequisito del rollback transaccional de salida (U-04). Deriva de
    :class:`PandoraExecutionError`, así que los callers que ya capturan la base la
    traducen al contrato ``success=False`` sin cambios.
    """

    def __init__(self, timeout_seconds: float) -> None:
        self.timeout_seconds = timeout_seconds
        super().__init__(f"Pandora excedió el timeout de {timeout_seconds:g}s ejecutando el Behavior Engine")


@dataclass(frozen=True, slots=True)
class PandoraConfig:
    pandora_exe: pathlib.Path
    game_path: pathlib.Path
    timeout_seconds: float = 300.0
    #: Quién la lanza. ``None`` = suelta, contra el ``Data`` físico; si no, dentro de MO2 (T-27).
    lanzador: LanzadorDePandora | None = None


@dataclass
class PandoraResult:
    success: bool
    return_code: int
    stdout: str
    stderr: str
    duration_seconds: float
    #: Detalle canónico del fallo, vacío en éxito (contrato ``success``/``message``
    #: de ``AGENTS.md``). Lo puebla el runner porque Pandora es una app GUI: su
    #: ``stdout``/``stderr`` puede venir vacío, y entonces el service armaba el
    #: message desde ``stderr or stdout or ""`` → vacío → ``normalize_tool_result``
    #: caía a "error desconocido".
    message: str = ""
    #: Líneas ``WARN`` atribuibles a esta corrida. No deciden el veredicto; viajan
    #: para que el operador vea qué revirtió el motor.
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _VeredictoDelLog:
    """Lo que ``Engine.log`` dice de ESTA corrida.

    ``fallas`` sólo se puebla con texto ATRIBUIBLE a esta corrida: afirmar un
    fallo sobre texto que puede pertenecer a otra convertiría un run exitoso en
    un falso rojo — el modo de fallo simétrico al que este mecanismo cierra.

    ``texto`` es la cola cruda del tramo. Existe porque el veredicto se apoya en
    un patrón de severidad **no verificado contra un log real**: si el formato
    fuera otro, ``fallas`` quedaría vacío y sin la cola cruda no habría ninguna
    pista de por qué. Es la red bajo la suposición, no decoración.
    """

    texto: str = ""
    fallas: tuple[str, ...] = ()
    advertencias: tuple[str, ...] = ()


def _rutas_candidatas_del_log(exe: pathlib.Path, output: pathlib.Path | None) -> tuple[pathlib.Path, ...]:
    """Dónde puede estar ``Engine.log``, sin elegir una sola a ciegas.

    Se sondean las dos ubicaciones plausibles en vez de apostar a una: junto al
    ejecutable (convención del resto de las herramientas) y bajo el directorio de
    salida que Sky-Claw le pasa por ``--output``. Mirar de más es gratis y evita
    que una suposición equivocada apague el mecanismo en silencio.
    """
    candidatas = [exe.parent / NOMBRE_DEL_LOG_DE_PANDORA]
    if output is not None:
        candidatas.append(output / NOMBRE_DEL_LOG_DE_PANDORA)
    return tuple(dict.fromkeys(candidatas))


#: Cuántos bytes, contados hacia atrás desde ``marca.tamano``, se hashean para
#: la huella de contenido. No hace falta hashear el archivo entero: alcanza con
#: una muestra acotada de lo que YA existía justo antes del punto de corte —
#: que un truncado-y-reescrito in-place produzca por azar el mismo contenido
#: en esa ventana es astronómicamente improbable para texto real (timestamps,
#: nombres de nodo, contadores).
_TAMANO_DE_MUESTRA_DE_HUELLA = 64 * 1024


def _huella_de_prefijo(ruta: pathlib.Path, hasta: int) -> bytes:
    """Hash de los últimos ``_TAMANO_DE_MUESTRA_DE_HUELLA`` bytes de ``ruta`` hasta el offset ``hasta``.

    Se llama DOS veces sobre la MISMA ventana lógica ``[hasta - muestra, hasta)``:
    una vez al medir (``hasta = tamano en ese momento``) y otra al leer
    (``hasta = marca.tamano``, la misma constante, contra el archivo como
    existe AHORA). Si difieren, el contenido que precede a la marca cambió —
    ver ``_MarcaDelLog.huella``.
    """
    if hasta <= 0:
        return b""
    inicio = max(0, hasta - _TAMANO_DE_MUESTRA_DE_HUELLA)
    with ruta.open("rb") as handle:
        handle.seek(inicio)
        muestra = handle.read(hasta - inicio)
    return hashlib.sha256(muestra).digest()


@dataclass(frozen=True, slots=True)
class _MarcaDelLog:
    """Tamaño, IDENTIDAD y HUELLA de contenido de una candidata, capturados ANTES de spawnear.

    La identidad (``st_dev``/``st_ino``) cierra el hueco de un archivo
    truncado y RECREADO (borrado + vuelto a crear, o rotado por otra
    herramienta): eso cambia el inode. Pero ``open(ruta, "w")`` —truncado IN
    PLACE— conserva el MISMO inode (verificado: en POSIX, truncar no
    reasigna la entrada de directorio). Sin la huella, ese caso pasaba el
    chequeo de identidad intacto, y si el contenido reescrito crecía más allá
    de la marca vieja, el escaneo arrancaba en un offset que ya no tiene
    relación con el contenido real — el mismo falso verde que la identidad
    cierra para el caso de recreación, pero sin cubrir éste (hallazgo qodo,
    PR #439, ronda de la ventana de lectura). La huella es un hash de la
    ventana de bytes justo antes del punto de corte: si ese contenido YA
    existente cambió, el offset ya no es confiable, sin importar qué diga la
    identidad. ``ino=0``/``dev=0``/``huella=b""`` marca "sin identidad previa"
    (archivo ausente al medir): no hay nada contra qué comparar, así que
    ambos chequeos se omiten y se lee desde el byte 0 del archivo nuevo.
    """

    tamano: int
    ino: int
    dev: int
    huella: bytes


def _marcas_del_log(rutas: tuple[pathlib.Path, ...]) -> dict[pathlib.Path, _MarcaDelLog | None]:
    """Tamaño, identidad y huella de cada candidata ANTES de spawnear; ausente ⇒ marca en cero.

    Esta marca es la que hace la atribución, y es deliberadamente distinta del
    mecanismo del hermano ``bodyslide_runner._leer_log``: BodySlide acota la
    corrida por una firma de inicio (``[#Log``) documentada en su fuente, y para
    Pandora **no hay una firma verificada**. Un offset en bytes no depende de
    ningún formato de log, así que no puede envejecer mal con una versión nueva
    del motor.

    ``None`` = marca NO VERIFICABLE (la ruta existe pero no se pudo medir: lock de
    otro proceso, permisos, error transitorio de red en un share). Deliberadamente
    distinto de la marca en cero (ausente): con cero se lee el archivo COMPLETO, y
    sobre un log que ya acumula corridas anteriores eso atribuiría a ESTA corrida
    los ``ERROR``/``FATAL`` de las anteriores — un falso rojo, tan malo como el
    falso verde que este módulo cierra (review CodeRabbit, PR #439). Sólo
    ``FileNotFoundError`` justifica la marca en cero: es el caso esperado y
    frecuente, dado que se sondean DOS candidatas y lo normal es que sólo una
    exista.
    """
    marcas: dict[pathlib.Path, _MarcaDelLog | None] = {}
    for ruta in rutas:
        try:
            estado = ruta.stat()
            huella = _huella_de_prefijo(ruta, estado.st_size)
            marcas[ruta] = _MarcaDelLog(tamano=estado.st_size, ino=estado.st_ino, dev=estado.st_dev, huella=huella)
        except FileNotFoundError:
            marcas[ruta] = _MarcaDelLog(tamano=0, ino=0, dev=0, huella=b"")
        except OSError as exc:
            logger.warning(
                "No se pudo medir '%s' antes de la corrida; su contenido no se usa para decidir: %s", ruta, exc
            )
            marcas[ruta] = None
    return marcas


def _acumular_severidades(bloque_crudo: bytes, fallas: list[str], advertencias: list[str]) -> None:
    """Parsea un bloque de LÍNEAS COMPLETAS y acumula en las listas del caller.

    El caller garantiza que ``bloque_crudo`` termina en un ``\\n`` (o es el
    resto final del tramo): nunca una línea partida a la mitad por un corte de
    bloque, que rompería un match de ``_PATRON_DE_SEVERIDAD`` (patrón de una
    sola línea).

    Deja de acumular en cada lista al llegar a ``_MAX_LINEAS_REPORTADAS`` —no
    al final, sobre la lista completa— para que el escaneo de un tramo enorme
    con miles de líneas que matchean no crezca en memoria sin cota.
    """
    texto = bloque_crudo.decode("utf-8", errors="replace")
    for severidad, resto in _PATRON_DE_SEVERIDAD.findall(texto):
        linea = f"{severidad}: {resto}".strip()
        if severidad in _SEVERIDADES_QUE_FALLAN:
            if len(fallas) < _MAX_LINEAS_REPORTADAS:
                fallas.append(linea)
        elif severidad == "WARN" and len(advertencias) < _MAX_LINEAS_REPORTADAS:
            advertencias.append(linea)


def _escanear_severidades(handle: IO[bytes], inicio: int, fin: int) -> _VeredictoDelLog:
    """Recorre ``[inicio, fin)`` en bloques acotados en memoria y clasifica por severidad.

    Reemplaza un ``read()`` único con techo —que sólo veía el PRIMER bloque del
    tramo, el bug que motivó esto (hallazgo qodo, PR #439)— por un recorrido
    COMPLETO: un ``ERROR``/``FATAL`` en cualquier posición del apéndice se
    detecta, sin importar qué tan grande sea. El techo de memoria lo da
    ``_TAMANO_DE_BLOQUE``, no el tamaño del tramo escaneado.

    Cortar exactamente en el último ``\\n`` de cada bloque es lo que hace esto
    seguro: ninguna línea queda partida entre dos bloques, y el byte ``\\n``
    nunca es parte de una secuencia UTF-8 multibyte, así que decodificar cada
    lado del corte por separado no puede partir un carácter a la mitad.
    """
    handle.seek(inicio)
    fallas: list[str] = []
    advertencias: list[str] = []
    cola = b""
    pendiente = b""
    restante = fin - inicio
    while restante > 0:
        bloque = handle.read(min(_TAMANO_DE_BLOQUE, restante))
        if not bloque:
            break
        restante -= len(bloque)
        pendiente += bloque
        ultimo_salto = pendiente.rfind(b"\n")
        if ultimo_salto == -1:
            if len(pendiente) > _MAX_BYTES_DE_LINEA_PENDIENTE:
                # Línea patológicamente larga sin salto (binario/corrupto): no
                # crecer sin cota. Clasificar ANTES de vaciar es lo que importa
                # acá — un ``ERROR:`` seguido de más de este techo sin `\n`
                # (posible, el patrón no exige línea corta) se perdía si se
                # descartaba sin pasar por `_acumular_severidades` (review
                # CodeRabbit, PR #439). La cola sigue sirviendo como
                # diagnóstico crudo aunque se corte el buffer.
                _acumular_severidades(pendiente, fallas, advertencias)
                cola = (cola + pendiente)[-_MAX_BYTES_DE_COLA:]
                pendiente = b""
            continue
        procesable, pendiente = pendiente[: ultimo_salto + 1], pendiente[ultimo_salto + 1 :]
        _acumular_severidades(procesable, fallas, advertencias)
        cola = (cola + procesable)[-_MAX_BYTES_DE_COLA:]
    if pendiente:
        # Tramo final sin salto de línea de cierre (fin de archivo).
        _acumular_severidades(pendiente, fallas, advertencias)
        cola = (cola + pendiente)[-_MAX_BYTES_DE_COLA:]
    return _VeredictoDelLog(
        texto=cola.decode("utf-8", errors="replace").strip(),
        fallas=tuple(fallas),
        advertencias=tuple(advertencias),
    )


def _leer_engine_log(marcas: dict[pathlib.Path, _MarcaDelLog | None]) -> _VeredictoDelLog:
    """Lee el tramo APENDEADO por esta corrida en TODAS las candidatas y combina los veredictos.

    Best-effort ante I/O: el log es señal adicional, no la condición de éxito. Si
    falta, si no creció, si se rotó (quedó más chico que su marca), si CAMBIÓ DE
    IDENTIDAD (truncado y recreado, ver ``_MarcaDelLog``) o si su marca no es
    verificable (``None``), esa candidata puntual queda no atribuible y se pasa
    a la siguiente.

    Combina en vez de retornar en la primera candidata que creció: hay DOS
    candidatas sondeadas (``exe.parent`` y ``output``, ver
    ``_rutas_candidatas_del_log``), y devolver apenas la primera con contenido
    dejaba una candidata posterior con un ``ERROR``/``FATAL`` real SIN
    escanear si la primera sólo tenía ``INFO``/``WARN`` — el mismo falso verde
    que este módulo existe para cerrar, sólo que a nivel de candidata en vez
    de a nivel de bloque de lectura (review CodeRabbit, PR #439).
    """
    fallas: list[str] = []
    advertencias: list[str] = []
    colas: list[str] = []
    for ruta, marca in marcas.items():
        if marca is None:
            # Marca no verificable: no hay base fiable para acotar el tramo a
            # esta corrida. Ya se logueó el warning al medir; no repetirlo acá.
            continue
        try:
            estado = ruta.stat()
            tamano = estado.st_size
            # Identidad distinta ⇒ el archivo que existía a la marca ya NO es
            # este: se truncó y recreó, se borró y recreó, o lo rotó otra
            # herramienta. El tamaño puede haber crecido de casualidad más allá
            # de la marca vieja; leer desde ese offset leería contenido sin
            # relación con lo que la marca midió. Sin identidad previa
            # (``marca.ino == 0``, archivo ausente al medir) no hay nada que
            # comparar y se sigue de largo al chequeo de tamaño normal.
            identidad_cambio = marca.ino != 0 and (estado.st_ino != marca.ino or estado.st_dev != marca.dev)
            if identidad_cambio:
                logger.warning(
                    "'%s' cambió de identidad durante la corrida (truncado/recreado); su contenido no se usa para decidir.",
                    ruta,
                )
                continue
            # Truncado IN PLACE (``open(ruta, "w")``): la identidad NO cambia
            # (mismo inode), así que el chequeo de arriba no lo ve. Si el
            # contenido que precede a la marca cambió, el offset ya no es
            # confiable aunque el tamaño haya crecido más allá de la marca
            # vieja. Sólo vale la pena mirar cuando ``tamano > marca.tamano``:
            # sin crecimiento el chequeo de "se achicó"/"no atribuible" de
            # abajo ya hace ``continue`` sin necesitar la huella.
            if marca.tamano > 0 and tamano > marca.tamano:
                huella_actual = _huella_de_prefijo(ruta, marca.tamano)
                if huella_actual != marca.huella:
                    logger.warning(
                        "'%s' cambió su contenido previo a la marca durante la corrida "
                        "(truncado in-place); su contenido no se usa para decidir.",
                        ruta,
                    )
                    continue
            if tamano <= marca.tamano:
                # No creció (log ausente o sin escritura) o se rotó (más chico que
                # la marca). En ambos casos no hay tramo atribuible a esta corrida.
                if tamano < marca.tamano:
                    logger.warning("'%s' se achicó durante la corrida; su contenido no se usa para decidir.", ruta)
                continue
            with ruta.open("rb") as handle:
                veredicto_candidata = _escanear_severidades(handle, marca.tamano, tamano)
        except FileNotFoundError:
            # Esperado: la marca fue 0 porque no existía, y sigue sin existir (o
            # dejó de existir entre la marca y la lectura). No es una condición
            # de error digna de warning en cada corrida normal (review Copilot,
            # PR #439) — con dos candidatas sondeadas, lo típico es que una falte.
            continue
        except OSError as exc:
            logger.warning("No se pudo leer '%s': %s", ruta, exc)
            continue

        # Mismo tope por categoría que aplica cada `_escanear_severidades`
        # individual, ahora sobre el TOTAL combinado: dos candidatas con 15
        # fallas cada una no deben sumar 30 líneas al reporte.
        for linea in veredicto_candidata.fallas:
            if len(fallas) < _MAX_LINEAS_REPORTADAS:
                fallas.append(linea)
        for linea in veredicto_candidata.advertencias:
            if len(advertencias) < _MAX_LINEAS_REPORTADAS:
                advertencias.append(linea)
        if veredicto_candidata.texto:
            colas.append(veredicto_candidata.texto)

    return _VeredictoDelLog(
        texto="\n---\n".join(colas),
        fallas=tuple(fallas),
        advertencias=tuple(advertencias),
    )


class PandoraRunner:
    """Asynchronous runner for Pandora Behavior Engine."""

    def __init__(self, config: PandoraConfig):
        self.config = config
        #: Aviso de la última corrida si ``Settings.json`` no volvió a su estado previo.
        #: Vive en el runner y no sólo en el resultado porque ante un timeout o una
        #: cancelación no hay resultado: el servicio lo lee para no cerrar la TX
        #: como revertida (revisión adversarial #1215).
        self.aviso_de_settings: str | None = None

    @property
    def output_path(self) -> pathlib.Path:
        output_path = pandora_output_target(game=self.config.game_path)
        if output_path is None:
            raise PandoraExecutionError(
                "No se pudo resolver game_path para construir el destino administrado Pandora_Output."
            )
        return output_path

    async def run_pandora(self) -> PandoraResult:
        """Ejecuta Pandora en modo automático para Skyrim Special Edition.

        Al final consulta ``VETO_DE_RESTAURAR_SETTINGS``: si el servicio lo fijó y
        devuelve False (lease perdida), ``Settings.json`` no se restaura. Tampoco si no
        hay prueba de que Pandora terminó: puede seguir leyéndolo (T-27).
        """
        logger.info("[M-02] Executing Pandora Behavior Engine...")
        self.aviso_de_settings = None
        start_time = time.monotonic()
        game_path = self.config.game_path.resolve()

        # Verificado contra el README de Monitor221hz/Pandora-Behaviour-Engine-Plus,
        # sección "Startup Arguments": las opciones declaradas son `--output` (o
        # `-o`), `--auto_run`, `--auto_close`, `--tesv` y `--skyrim_debug64`.
        #
        # Este runner pasaba además `--game "Skyrim Special Edition"` y `--auto`:
        # ninguno de los dos existe.
        #
        # `--auto_run`/`--auto_close` sí están confirmados en el README: corre el
        # motor reusando los mismos mods activos cacheados de la última corrida
        # exitosa, y cierra el motor automáticamente al terminar un lanzamiento.
        # Su semántica exacta de disparo (¿corre de inmediato, o solo habilita
        # cerrar sin intervención una vez que corrió?) no está probada en rig
        # real — pero omitirlos por completo es estrictamente peor: sin ellos
        # Pandora queda esperando en la GUI hasta el timeout de 300s y hace
        # rollback, con cero chance de completar. Con ellos hay lectura verificada
        # de que es el par documentado para correr desatendido. Pendiente de smoke
        # en rig real (`docs/pending_ooda_status.md`, U-04).
        #
        # `--tesv <ruta>` también está confirmado en el README ("Sets the path to
        # the game directory... Intended for users with Wabbajack 'Stock Game'
        # setup or with multiple installations."), o sea que declara el directorio
        # de juego explícitamente en vez de depender de que Pandora lo infiera de
        # `cwd` (que este runner ya fija a `game_path` más abajo, vía
        # ``run_capture(..., cwd=str(game_path))``). Pasarlo de más no rompe nada
        # y saca la corrida de depender de una detección implícita no verificada.
        #
        # Rig del 15/12/2026 (Pandora 5.0.0-beta): `--tesv` y `--output` se IGNORAN.
        # Pandora 5 lee las rutas de `<dir del exe>/Settings.json` y, si la salida
        # configurada no existe, escribe en la carpeta de datos del juego. Se siguen
        # pasando por si una versión las respeta, pero lo que decide es el archivo:
        # se fija antes de spawnear, se verifica después y se restaura siempre
        # (ver `pandora_settings`).
        output_path = self.output_path
        args = argv_de_pandora(self.config.pandora_exe, game_path, output_path)

        # Síncrono a propósito: con un `await` en el medio, una cancelación podía
        # caer después de escribir el archivo y antes de tener con qué restaurarlo.
        try:
            settings_previos = fijar_rutas_de_pandora(
                self.config.pandora_exe, datos=game_path / "Data", salida=output_path
            )
        except PandoraSettingsError as exc:
            logger.error("[M-02] No se pudo preparar el Settings.json de Pandora: %s", exc)
            raise PandoraExecutionError(f"No se pudo preparar el Settings.json de Pandora: {exc}") from exc

        puede_seguir_viva = False
        try:
            # Pandora 5 sólo respeta `outputPath` si la carpeta YA existe; el
            # move-aside del servicio la acaba de apartar.
            # `mutar_hasta_terminal` y no `to_thread` crudo: cancelar a éste suelta al
            # caller con el hilo vivo, y el restore del move-aside correría a la vez.
            try:
                await mutar_hasta_terminal(_crear_salida, output_path)
            except OSError as exc:
                raise PandoraExecutionError(f"No se pudo crear la salida de Pandora '{output_path}': {exc}") from exc

            # Marca del log ANTES de spawnear: es lo que acota el tramo a esta corrida.
            # Off-loop porque toca disco, igual que el post-check de ``bodyslide_runner``.
            rutas_de_log = _rutas_candidatas_del_log(self.config.pandora_exe, output_path)
            marcas = await asyncio.to_thread(_marcas_del_log, rutas_de_log)

            try:
                if self.config.lanzador is None:
                    stdout, stderr, return_code = await run_capture(
                        args,
                        timeout=self.config.timeout_seconds,
                        cwd=str(game_path),
                    )
                else:
                    stdout, stderr, return_code = await self.config.lanzador.lanzar(
                        PedidoDePandora(
                            exe=self.config.pandora_exe,
                            game_path=game_path,
                            salida=output_path,
                            timeout=self.config.timeout_seconds,
                        )
                    )
            except TimeoutError as exc:
                logger.error("Pandora execution timed out.")
                raise PandoraTimeoutError(self.config.timeout_seconds) from exc
            except Exception as exc:
                logger.error("Pandora execution failed: %s", exc)
                raise PandoraExecutionError(f"Failed to execute Pandora: {exc}") from exc

            # Si Pandora no encontró la salida, ya escribió en otro lado y dejó
            # asentado dónde: esa carpeta queda FUERA del rollback del servicio.
            salida_usada = salida_que_usara_pandora(self.config.pandora_exe)
        except BaseException as exc:
            # También una cancelación: el broker la marca si no pudo confirmar el final del proceso.
            puede_seguir_viva = exception_forbids_rollback(exc)
            raise
        finally:
            aviso_de_settings = self._devolver_settings(
                settings_previos,
                output_path,
                VETO_DE_RESTAURAR_SETTINGS.get(),
                puede_seguir_viva=puede_seguir_viva,
            )
            self.aviso_de_settings = aviso_de_settings

        # El exit code NO reporta el resultado del parcheo: el motor es
        # error-tolerant por diseño (revierte el nodo inválido y sigue), así que
        # sale 0 habiendo descartado mods de animación. `Engine.log` es la única
        # señal de qué se aplicó. Ver el bloque de constantes de arriba.
        veredicto = await asyncio.to_thread(_leer_engine_log, marcas)
        salida_respetada = salida_usada is not None and misma_ruta(salida_usada, output_path)
        success = return_code == 0 and not veredicto.fallas and salida_respetada

        message = ""
        if not success:
            message = self._diagnostico(return_code=return_code, veredicto=veredicto)
            if not salida_respetada:
                message = self._salida_desviada(esperada=output_path, usada=salida_usada) + "\n" + message
            logger.error("[M-02] Pandora no produjo una corrida válida: %s", message)
        elif veredicto.texto and not veredicto.fallas and not veredicto.advertencias:
            # El log creció pero ninguna línea matcheó `_PATRON_DE_SEVERIDAD`: o
            # el formato real de Pandora difiere del asumido (README, sección de
            # logging, no verificado contra un log real), o la corrida escribió
            # texto sin severidad reconocible. `_diagnostico` sólo adjunta la
            # cola cruda cuando `not success` — acá `success` es True, así que
            # sin este log la única red del formato no verificado se descarta en
            # silencio, dejando CERO señal diagnóstica para el escenario exacto
            # que este módulo existe para cerrar (hallazgo qodo, PR #439).
            logger.warning(
                "[M-02] Engine.log creció pero ninguna línea matcheó el patrón de severidad esperado; "
                "el veredicto sigue por exit code. Cola: %s",
                veredicto.texto,
            )

        return PandoraResult(
            success=success,
            return_code=return_code,
            stdout=stdout.decode(errors="replace"),
            stderr=stderr.decode(errors="replace"),
            duration_seconds=time.monotonic() - start_time,
            message=message,
            warnings=[*veredicto.advertencias, *([aviso_de_settings] if aviso_de_settings else [])],
        )

    @staticmethod
    def _devolver_settings(
        previos: SettingsPrevios,
        output_path: pathlib.Path,
        debe_restaurar: Callable[[], bool] | None,
        *,
        puede_seguir_viva: bool = False,
    ) -> str | None:
        """Devuelve ``Settings.json`` a su estado previo; el aviso para el resultado si no pudo.

        Con el veto (el servicio perdió la lease del lock) NO restaura: otra corrida
        puede ser dueña del archivo ahora, y escribir los bytes de antes la pisaría.
        Con ``puede_seguir_viva`` tampoco: Pandora lo relee y lo reescribe mientras corre.
        Son los mismos dos criterios que aplica el move-aside de la salida.
        """
        if puede_seguir_viva:
            aviso = (
                f"No se pudo confirmar que Pandora haya terminado: {previos.ruta} no se restauró y sigue "
                f"apuntando a '{output_path}'."
            )
        elif debe_restaurar is not None and not debe_restaurar():
            aviso = (
                f"Se perdió el lock de la corrida: {previos.ruta} no se restauró para no pisar a otra "
                f"corrida, y puede seguir apuntando a '{output_path}'."
            )
        else:
            try:
                restaurar_settings(previos)
            except OSError as exc:
                aviso = (
                    f"No se pudo devolver {previos.ruta} a su estado previo; quedó apuntando a '{output_path}': {exc}"
                )
            else:
                return None
        aviso += " " + _guardar_original(previos)
        logger.error("[M-02] %s", aviso)
        return aviso

    @staticmethod
    def _salida_desviada(*, esperada: pathlib.Path, usada: pathlib.Path | None) -> str:
        """Causa legible cuando Pandora no escribió en la salida administrada."""
        if usada is None:
            return (
                f"No se pudo confirmar que Pandora escribiera en '{esperada}': su {NOMBRE_DE_SETTINGS} "
                "quedó ilegible o sin salida configurada. Su salida puede haber quedado en otra carpeta."
            )
        return (
            f"Pandora escribió en '{usada}' y no en '{esperada}' (su {NOMBRE_DE_SETTINGS} quedó apuntando ahí). "
            "Sky-Claw no protege esa carpeta: revisala, sus archivos pueden haber cambiado."
        )

    @staticmethod
    def _diagnostico(*, return_code: int, veredicto: _VeredictoDelLog) -> str:
        """Arma la causa legible del fallo.

        Nombrar POR QUÉ falló importa especialmente acá: el desenlace nuevo
        —"salió con código 0 pero descartó mods"— es indistinguible de un éxito
        para cualquiera que mire sólo el exit code, que es exactamente cómo
        llegaba hasta ahora.
        """
        if veredicto.fallas:
            return (
                f"Pandora terminó con código {return_code} pero {NOMBRE_DEL_LOG_DE_PANDORA} "
                f"reporta {len(veredicto.fallas)} falla(s). El motor es error-tolerant: revierte el "
                "nodo inválido y sigue, así que el exit code no refleja qué mods de animación se "
                "aplicaron. Los behaviors de los mods fallados NO se generaron.\n" + "\n".join(veredicto.fallas)
            )
        causa = f"Pandora terminó con código {return_code}."
        if veredicto.texto:
            # El log creció pero no se le reconoció ninguna severidad: o el fallo no
            # se loguea con el formato del README, o el formato cambió. Adjuntar la
            # cola cruda es lo único que deja diagnosticar cuál de las dos es.
            causa += f"\n--- {NOMBRE_DEL_LOG_DE_PANDORA} ---\n{veredicto.texto}"
        return causa
