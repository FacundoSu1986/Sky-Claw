"""Inventario y backup consistente del estado LEGADO de coordinación (D-01 / R-01).

Qué resuelve
------------
Antes de la unificación, ``locks.db``, ``journal.db`` y ``snapshots/`` vivían bajo
``.skyclaw_backups/`` **relativo al ``cwd``** del proceso. Al mover la base a
``SystemPaths.lock_state_dir()``, el estado viejo **no desaparece**: queda en
disco, huérfano, y el operador no tiene forma de verlo ni de consultar su
audit trail. Un journal antiguo intacto pero invisible no cumple el contrato:
se abandona en silencio.

Este módulo es SÓLO LECTURA sobre el estado legado. No adopta, no mueve, no
borra, no renombra y no fusiona nada:

- **inventaría** las raíces conocidas y el estado de cada base;
- si el operador lo pide explícitamente, produce un **backup consistente**
  usando la API de backup de SQLite (``sqlite3.Connection.backup``), que
  serializa a través del mecanismo de la propia base. Nunca copia un archivo
  ``.db`` abierto como bytes planos: eso puede capturar un ``-wal`` a medio
  componer y producir una copia que abre pero miente.
- **bloquea mutaciones** ante incertidumbre: si hay una TX pendiente, un
  receipt sin resolver, la base es ilegible o el inventario falla, el
  resultado lo declara y el llamador debe detener el cutover.

Por qué ``sqlite3.Connection.backup`` y no ``shutil.copy2``
------------------------------------------------------------
Una base en WAL tiene tres archivos (``.db``, ``-wal``, ``-shm``) y el ``.db``
puede no contener las transacciones confirmadas más recientes. Copiar sólo el
``.db`` de una base viva produce un archivo que **abre bien y perdió commits**:
el peor modo de fallo posible para un backup. La API de backup lee a través de
la conexión y compone un destino consistente con una sola transacción de
lectura, sin requerir que el origen esté cerrado.

Contrato de estado (vocabulario cerrado)
----------------------------------------
``AUSENTE``      no hay base en esa raíz (nada que inventariar).
``OK``           base legible y sin señales de trabajo en vuelo.
``PENDIENTE``    hay al menos una operación ``pending``/no terminal.
``ILEGIBLE``     el archivo existe pero no se puede leer como base SQLite, o se
                 lee pero no se puede afirmar qué contiene (p. ej. hay un
                 ``*-wal.corrupted.*`` apartado al lado, o SQLite descartaría
                 una parte de su ``-wal``).
``SIN_PERMISO``  existe pero el proceso no puede abrirlo.

Sólo ``OK``/``AUSENTE`` permiten avanzar. El resto ⇒ HOLD (no mutar).
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import pathlib
import sqlite3
import stat
import struct
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Final

from sky_claw.app.db.handoffs import HANDOFF_STATES_ACTIVOS, HandoffState, SweepReceiptState
from sky_claw.app.db.journal import OperationStatus, TransactionStatus
from sky_claw.app.security.links import tamano_de_arbol_propio

logger = logging.getLogger(__name__)

#: Vocabulario cerrado del estado de una base legada.
ESTADO_AUSENTE: Final[str] = "AUSENTE"
ESTADO_OK: Final[str] = "OK"
ESTADO_PENDIENTE: Final[str] = "PENDIENTE"
ESTADO_ILEGIBLE: Final[str] = "ILEGIBLE"
ESTADO_SIN_PERMISO: Final[str] = "SIN_PERMISO"

#: Estados que AUTORIZAN a continuar. Cualquier otro exige HOLD.
ESTADOS_ADMISIBLES: Final[frozenset[str]] = frozenset({ESTADO_AUSENTE, ESTADO_OK})

#: Archivos que componen el estado de coordinación legado.
_ARCHIVO_LOCKS: Final[str] = "locks.db"
_ARCHIVO_JOURNAL: Final[str] = "journal.db"
_SUBDIR_SNAPSHOTS: Final[str] = "snapshots"

#: Estados CERRADOS de una transacción, derivados de ``TransactionStatus``.
#: Todo lo demás —incluido un valor desconocido— cuenta como ABIERTO: ante un
#: estado que este módulo no sabe interpretar, bloquear es lo correcto.
_TX_CERRADAS: Final[frozenset[str]] = frozenset(
    {TransactionStatus.COMMITTED.value, TransactionStatus.ROLLED_BACK.value}
)

#: Estados CERRADOS de una entrada de journal, derivados de ``OperationStatus``.
#: Sólo ``started`` es trabajo en vuelo: un ``started`` sobreviviente es una
#: operación que se interrumpió. ``completed`` ES un desenlace (R7: R6 lo omitía
#: y cada TX confirmada con entradas completas quedaba en HOLD perpetuo). Se
#: deriva por diferencia para que un estado NUEVO del enum cuente como abierto
#: hasta que alguien decida lo contrario. Un valor desconocido también.
_ENTRADAS_ABIERTAS: Final[frozenset[str]] = frozenset({OperationStatus.STARTED.value})
_ENTRADAS_CERRADAS: Final[frozenset[str]] = frozenset(s.value for s in OperationStatus) - _ENTRADAS_ABIERTAS

#: Handoffs de deployment: los estados ACTIVOS reclaman un artifact físico y son
#: evidencia viva (``HANDOFF_STATES_ACTIVOS``, contrato de ``handoffs.py``). Se
#: declaran cerrados sólo los TERMINALES del enum; un estado desconocido cuenta
#: abierto.
_HANDOFFS_CERRADOS: Final[frozenset[str]] = frozenset(s.value for s in HandoffState) - frozenset(
    s.value for s in HANDOFF_STATES_ACTIVOS
)

#: Receipts de stale sweep: ``unresolved`` es evidencia de una corrida
#: interrumpida que el reconciler todavía no adjudicó. Los otros tres estados
#: son resoluciones durables.
_RECEIPTS_CERRADOS: Final[frozenset[str]] = frozenset(s.value for s in SweepReceiptState) - {
    SweepReceiptState.UNRESOLVED.value
}

#: Tablas del journal productivo que portan estado, con su columna y los
#: valores CERRADOS. ESTA tabla es el contrato con ``journal.py`` y
#: ``handoffs.py``: si una tabla declarada acá no existe en la base
#: inspeccionada, el inventario NO puede afirmar que no hay trabajo pendiente y
#: la marca ILEGIBLE. Las auxiliares (handoffs y receipts) se crean en cada
#: ``OperationJournal.open()`` desde #493, así que el binario anterior a D-01
#: siempre las tiene: su ausencia es un esquema desconocido, no «cero».
#: Cada entrada lleva su consulta como LITERAL completo: no se compone SQL en
#: runtime (ni con nombres constantes), así no hay superficie de inyección que
#: auditar (bandit B608).
_CONTRATO_JOURNAL: Final[dict[str, tuple[str, frozenset[str]]]] = {
    "transactions": ("SELECT status FROM transactions", _TX_CERRADAS),
    "journal_entries": ("SELECT status FROM journal_entries", _ENTRADAS_CERRADAS),
    "deployment_handoffs": ("SELECT state FROM deployment_handoffs", _HANDOFFS_CERRADOS),
    "stale_pending_sweep_receipts": ("SELECT state FROM stale_pending_sweep_receipts", _RECEIPTS_CERRADOS),
}
_TABLAS_JOURNAL: Final[tuple[str, ...]] = tuple(_CONTRATO_JOURNAL)

#: Tabla de ``locks.db`` y su columna de vencimiento. ``resource_locks`` es un
#: lease: una fila con ``expires_at`` en el pasado es residuo histórico, no un
#: agente trabajando. Contar filas sin mirar el reloj convertiría cualquier
#: lease vieja en un HOLD perpetuo.
_TABLA_LOCKS: Final[str] = "resource_locks"
_COLUMNA_VENCIMIENTO: Final[str] = "expires_at"

#: Sufijo con el que el recovery anterior a H-1 apartaba el ``-wal`` ante cualquier
#: error, y bytes del encabezado de un WAL: hasta ahí no hay ninguna transacción.
_SUFIJO_WAL_APARTADO: Final[str] = "-wal.corrupted."
_BYTES_ENCABEZADO_WAL: Final[int] = 32

#: Formato del WAL (https://www.sqlite.org/fileformat2.html#the_write_ahead_log):
#: bytes del encabezado de cada cuadro y firma del archivo, cuyo último bit dice el
#: orden de bytes con el que se calcularon los checksums.
_BYTES_ENCABEZADO_CUADRO: Final[int] = 24
_FIRMA_WAL: Final[int] = 0x377F0682
#: Cada vez que el WAL vuelve a empezar, su primera marca sube en uno: un resto lleva la de una
#: generación anterior. Es una cota holgada; el contador del encabezado no sirve, porque es de
#: cada conexión y con más de una queda por debajo de la edad real de los restos.
_GENERACIONES_DE_RESTOS: Final[int] = 1 << 20


@dataclass(frozen=True)
class InformeDeBase:
    """Estado de UNA base dentro de una raíz legada."""

    ruta: pathlib.Path
    estado: str
    detalle: str = ""
    operaciones_no_terminales: int = 0

    @property
    def admisible(self) -> bool:
        return self.estado in ESTADOS_ADMISIBLES


@dataclass(frozen=True)
class InformeDeRaiz:
    """Inventario de una raíz legada conocida."""

    raiz: pathlib.Path
    existe: bool
    bases: tuple[InformeDeBase, ...] = ()
    snapshots: int = 0
    snapshots_bytes: int = 0

    @property
    def admisible(self) -> bool:
        """True SÓLO si todo lo inventariado es admisible.

        Una raíz inexistente es admisible (no hay nada que preservar); una raíz
        con una base pendiente o ilegible no lo es.
        """
        return all(b.admisible for b in self.bases)

    @property
    def bloqueos(self) -> tuple[str, ...]:
        """Motivos concretos por los que esta raíz no admite el cutover."""
        return tuple(
            f"{b.ruta.name}: {b.estado}" + (f" ({b.detalle})" if b.detalle else "")
            for b in self.bases
            if not b.admisible
        )


@dataclass(frozen=True)
class InventarioLegado:
    """Inventario completo del estado legado conocido."""

    raices: tuple[InformeDeRaiz, ...] = ()
    errores: tuple[str, ...] = field(default_factory=tuple)

    @property
    def admisible(self) -> bool:
        """Autoriza el cutover sólo si no hay bloqueos NI errores de inventario."""
        if self.errores:
            return False
        return all(r.admisible for r in self.raices)

    @property
    def bloqueos(self) -> tuple[str, ...]:
        motivos: list[str] = list(self.errores)
        for raiz in self.raices:
            motivos.extend(f"{raiz.raiz}: {m}" for m in raiz.bloqueos)
        return tuple(motivos)

    @property
    def hay_estado_legado(self) -> bool:
        return any(r.existe for r in self.raices)


def _uri_solo_lectura(ruta: pathlib.Path, *, inmutable: bool) -> str:
    """URI SQLite canónica de *ruta* (R7 / H3).

    Interpolar la ruta cruda en ``file:{ruta}?mode=ro`` la corta en el primer
    ``?`` o ``#`` y decodifica ``%xx``: con un directorio llamado ``a#b`` SQLite
    intenta abrir ``a`` —otra base, o ninguna— y el veredicto deja de hablar del
    archivo real. Se escapa toda la ruta salvo ``/`` y ``:`` (letra de unidad).
    Forma resultante: POSIX ``file:///a/b``, Windows ``file:///C:/a/b`` y UNC
    ``file:////srv/share/b`` (autoridad vacía; la ruta conserva el ``//``).
    """
    absoluta = ruta.absolute().as_posix()
    if not absoluta.startswith("/"):
        absoluta = "/" + absoluta
    consulta = "mode=ro&immutable=1" if inmutable else "mode=ro"
    # ``surrogateescape``: en POSIX una ruta real puede traer bytes no UTF-8
    # (Python los representa como surrogates). Se codifican a sus bytes
    # ORIGINALES, que es lo que SQLite tiene que abrir; un ``quote`` estricto
    # lanzaba ``UnicodeEncodeError`` y el inventario reventaba sin clasificar.
    return "file://" + urllib.parse.quote(absoluta, safe="/:", errors="surrogateescape") + "?" + consulta


class _WalDescartadoError(sqlite3.DatabaseError):
    """Abrir la base dejaría afuera trabajo que está en su ``-wal``.

    Es un ``sqlite3.DatabaseError`` para que cada lector del módulo la trate como lo que
    es: una base que no se puede leer entera.
    """


def _suma_de_wal(datos: bytes, orden: str, previa: tuple[int, int] = (0, 0)) -> tuple[int, int]:
    """Checksum acumulado del formato WAL sobre *datos* (múltiplo de 8 bytes)."""
    a, b = previa
    palabras = iter(struct.unpack(f"{orden}{len(datos) // 4}I", datos))
    for par, impar in zip(palabras, palabras, strict=True):
        a = (a + par + b) & 0xFFFFFFFF
        b = (b + impar + a) & 0xFFFFFFFF
    return a, b


def _wal_se_lee_entero(ruta_wal: pathlib.Path) -> bool:
    """¿SQLite llega hasta el último commit escrito en *ruta_wal*? Sólo lee el archivo.

    SQLite lee cuadros mientras lleven las marcas del encabezado y siga la cadena de
    checksums; en el primero que no cumple corta **sin avisar**. Acá se recorre la misma
    cadena y se mira si después del corte queda un commit de esta generación del WAL.

    No cuentan los restos de antes de un checkpoint (llevan la marca de una generación
    anterior) ni una transacción sin confirmar (no tiene cuadro de commit). Límite: si el
    daño borró o recortó justo el campo de commit del último cuadro, o le dejó la marca de
    una generación anterior, no queda rastro de que se confirmó.
    """
    with ruta_wal.open("rb") as archivo:
        encabezado = archivo.read(_BYTES_ENCABEZADO_WAL)
        if not archivo.peek(1):
            return True  # vacío o sólo el encabezado: no hay ninguna transacción
        firma, _version, pagina = struct.unpack(">III", encabezado[:12])
        orden = ">" if firma & 1 else "<"
        suma = _suma_de_wal(encabezado[:24], orden)
        if firma & ~1 != _FIRMA_WAL or struct.pack(">II", *suma) != encabezado[24:]:
            return False  # SQLite ignora el archivo entero
        marcas = encabezado[16:24]
        generacion = int.from_bytes(marcas[:4], "big")
        largo = _BYTES_ENCABEZADO_CUADRO + pagina
        sqlite_sigue = True
        while cuadro := archivo.read(largo):
            marca = cuadro[8:12]
            if len(marca) == 4:
                edad = (generacion - int.from_bytes(marca, "big")) % (1 << 32)
                es_resto = 0 < edad <= _GENERACIONES_DE_RESTOS
            else:
                es_resto = not sqlite_sigue  # recortado antes de la marca: sólo si ya venían restos
            en_cadena = False
            if len(cuadro) < largo:
                sqlite_sigue = False  # SQLite no lee un cuadro recortado
            elif sqlite_sigue:
                suma = _suma_de_wal(cuadro[:8] + cuadro[_BYTES_ENCABEZADO_CUADRO:], orden, suma)
                en_cadena = struct.pack(">II", *suma) == cuadro[16:24]
                sqlite_sigue = en_cadena and cuadro[8:16] == marcas and any(cuadro[:4])
            # ``en_cadena`` con otra marca: el checksum no la cubre, así que el cuadro es de
            # esta generación y lo dañado es la marca; no es un resto.
            es_commit = any(cuadro[4:8])
            if not sqlite_sigue and es_commit and (en_cadena or not es_resto):
                return False
    return True


def _exigir_wal_entero(ruta: pathlib.Path, ruta_wal: pathlib.Path) -> None:
    """Lanza :class:`_WalDescartadoError` si abrir *ruta* perdería algo de su ``-wal``."""
    if os.stat(ruta).st_size == 0:
        # Con la base en 0 bytes SQLite BORRA el ``-wal`` al abrirla, aun en ``mode=ro``.
        motivo = f"{ruta.name} está vacía (0 bytes) y abrirla borraría {ruta_wal.name}"
    elif not _wal_se_lee_entero(ruta_wal):
        motivo = f"{ruta_wal.name} está dañado y puede tener operaciones confirmadas que la base no tiene"
    else:
        return
    raise _WalDescartadoError(
        f"{motivo}; no lo borres ni abras la base con otro programa: "
        "ver §2.2 de docs/operations/d01_cutover_base_de_coordinacion.md"
    )


def _abrir_solo_lectura(ruta: pathlib.Path) -> sqlite3.Connection:
    """Abre una base existente para LEER, sin modificar su contenido.

    Hay dos modos, y la elección no es cosmética:

    - **``immutable=1``** cuando NO hay ``-wal`` al lado. No crea ``-shm`` ni
      toca nada. A cambio, SQLite asume que nadie escribe: por eso
      :func:`inspeccionar_base` compara la firma del archivo antes y después y
      declara ILEGIBLE si cambió (no elimina la carrera TOCTOU; la detecta
      cuando deja rastro, y el cutover en frío es la precondición real).
    - **``mode=ro``** cuando SÍ hay ``-wal``. ``immutable=1`` **ignora el WAL**
      por contrato, así que leería un estado viejo y podría contar menos trabajo
      pendiente del que hay: sería reintroducir el fail-open de REV-01 por otra
      puerta. Con ``mode=ro`` SQLite PUEDE crear ``-shm`` (y, si el directorio es
      escribible, también ``-wal``) en el origen: es un efecto colateral
      aceptado y documentado, no una garantía de «cero rastro».

    ``mode=ro`` es deliberado en ambos casos: con el modo por defecto, abrir una
    ruta inexistente la CREARÍA, y este módulo no debe crear estado.

    Es la única puerta de lectura del módulo (inventario, huella, integridad y backup):
    por eso acá, y no en cada lector, se exige que SQLite pueda leer el ``-wal`` hasta el
    último commit. Si no, lanza :class:`_WalDescartadoError` sin abrir nada.
    """
    ruta_wal = ruta.with_name(ruta.name + "-wal")
    hay_wal = _presente(ruta_wal)
    if hay_wal:
        _exigir_wal_entero(ruta, ruta_wal)
    return sqlite3.connect(_uri_solo_lectura(ruta, inmutable=not hay_wal), uri=True)


def _presente(ruta: pathlib.Path) -> bool:
    """¿Hay algo en *ruta*? Sólo «no existe» cuenta como ausencia.

    ``Path.exists()`` devuelve ``False`` ante CUALQUIER ``OSError`` (Python
    3.14 incluye ``PermissionError``): una raíz bajo un directorio sin permiso
    de búsqueda se leía como «no hay estado legado» y la admisión la aceptaba.
    Acá sólo ``FileNotFoundError`` es ausencia; cualquier otro error se
    PROPAGA y el llamador lo convierte en bloqueo.
    """
    try:
        os.stat(ruta)
    except FileNotFoundError:
        # Un ENLACE roto (destino en una unidad desmontada o movido) no prueba que
        # no haya estado: sólo que hoy no se alcanza. Se distingue con ``lstat``.
        # El enlace roto puede ser la ruta o CUALQUIER ancestro (p. ej. un
        # directorio de lanzamiento que apuntaba a una unidad desmontada): en
        # ambos casos el estado puede existir y no alcanzarse.
        for componente in (ruta, *ruta.parents):
            try:
                os.lstat(componente)
            except FileNotFoundError:
                continue
            try:
                os.stat(componente)
            except FileNotFoundError:
                raise OSError(f"enlace roto: el destino de {componente} no existe o no está montado") from None
            break  # el ancestro más cercano que existe se resuelve: ausencia genuina
        return False
    # ``NotADirectoryError`` NO es ausencia: significa que un componente de la
    # ruta es un archivo (p. ej. ``.skyclaw_backups`` no es un directorio). Es
    # un estado que nadie entiende y se propaga como bloqueo.
    return True


def _firma(ruta: pathlib.Path) -> tuple[tuple[int, int, int] | None, bool]:
    """(tamaño, mtime_ns, inodo) de la base y presencia de su ``-wal``."""
    try:
        st = os.stat(ruta)
        base: tuple[int, int, int] | None = (st.st_size, st.st_mtime_ns, st.st_ino)
    except FileNotFoundError:
        base = None
    return base, _presente(ruta.with_name(ruta.name + "-wal"))


class _TablaAusenteError(Exception):
    """La base existe pero no tiene una tabla que el inventario necesita.

    No es un error de lectura: es un **esquema desconocido**. Distinguirlo de
    "cero pendientes" es el punto entero de REV-01.
    """


class _DatoInvalidoError(Exception):
    """Una fila tiene un valor que el contrato no admite (NULL, no finito, texto).

    No se interpreta: un vencimiento ``NULL`` o ``NaN`` no es «vencida» ni
    «viva», es una base que no se puede afirmar. ILEGIBLE.
    """


def _tablas_de(conn: sqlite3.Connection) -> frozenset[str]:
    """Nombres de las tablas presentes en la base."""
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return frozenset(fila[0] for fila in cursor.fetchall())


def _contar_abiertas(conn: sqlite3.Connection, tabla: str) -> int:
    """Filas cuyo estado no está entre los CERRADOS del contrato. SQL literal.

    Se filtra en Python y no con ``NOT IN``: en SQL ``NULL NOT IN (...)`` es
    NULL y la fila desaparece del conteo. Un ``NULL`` o un estado que no se
    reconoce cuenta como abierto: es la lectura fail-closed. El nombre de la
    consulta sale de ``_CONTRATO_JOURNAL`` (literales), nunca de datos externos.
    """
    if tabla not in _CONTRATO_JOURNAL:  # pragma: no cover - defensa contra un mapa mal editado
        raise _TablaAusenteError(f"tabla no contemplada: {tabla}")
    consulta, cerradas = _CONTRATO_JOURNAL[tabla]
    cursor = conn.execute(consulta)
    return sum(1 for (estado,) in cursor.fetchall() if estado is None or str(estado) not in cerradas)


def _vencimiento(valor: object) -> float:
    """Convierte ``expires_at`` o lanza ``_DatoInvalidoError``. Nunca adivina."""
    if valor is None or isinstance(valor, bool):
        raise _DatoInvalidoError(f"resource_locks.expires_at inválido: {valor!r}")
    try:
        numero = float(valor)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise _DatoInvalidoError(f"resource_locks.expires_at inválido: {valor!r}") from exc
    if not math.isfinite(numero):
        raise _DatoInvalidoError(f"resource_locks.expires_at no finito: {valor!r}")
    return numero


def _contar_leases_vivas(conn: sqlite3.Connection, ahora: float) -> int:
    """Leases con ``expires_at`` en el futuro, medido contra ``ahora``.

    El reloj es el mismo que usa ``DistributedLockManager`` (``time.time()``),
    así que vencimiento acá y vencimiento allá coinciden. Una fila vieja NO
    bloquea: es residuo, no un agente trabajando. Una lease vencida tampoco
    demuestra que su titular haya muerto: sólo que ya no reclama el recurso.
    """
    cursor = conn.execute("SELECT expires_at FROM resource_locks")
    return sum(1 for (vence,) in cursor.fetchall() if _vencimiento(vence) > ahora)


#: Tablas que CADA base legada debe tener para que el inventario pueda afirmar
#: algo. Si falta alguna, el veredicto es ILEGIBLE (bloquea), no "cero".
_TABLAS_REQUERIDAS: Final[dict[str, tuple[str, ...]]] = {
    _ARCHIVO_JOURNAL: _TABLAS_JOURNAL,
    _ARCHIVO_LOCKS: (_TABLA_LOCKS,),
}


def _pendientes_de_la_base(conn: sqlite3.Connection, nombre: str, ahora: float) -> int:
    """Señales de trabajo en vuelo en UNA base, según su nombre de archivo.

    Lanza ``_TablaAusenteError`` si falta una tabla declarada: la ausencia del
    esquema no es evidencia de que no haya trabajo pendiente. **Nunca** se
    devuelve 0 por no haber podido consultar.
    """
    requeridas = _TABLAS_REQUERIDAS.get(nombre)
    if requeridas is None:
        # Base ajena al contrato: readable es todo lo que se puede afirmar.
        return 0
    presentes = _tablas_de(conn)
    faltantes = [t for t in requeridas if t not in presentes]
    if faltantes:
        raise _TablaAusenteError(f"faltan tablas del esquema conocido: {', '.join(faltantes)}")
    if nombre == _ARCHIVO_JOURNAL:
        return sum(_contar_abiertas(conn, tabla) for tabla in _TABLAS_JOURNAL)
    return _contar_leases_vivas(conn, ahora)


def _indice_de_la_columna(cursor: sqlite3.Cursor) -> int | None:
    """Posición de ``status`` en el resultado, o ``None`` si no está.

    Se resuelve por nombre sobre ``cursor.description`` y no se asume un orden
    fijo: una base ajena o una versión vieja del esquema puede tener las columnas
    en otro orden, y leer por posición adivinada convertiría el inventario en una
    fuente de falsos ``PENDIENTE``.
    """
    if cursor.description is None:
        return None
    for posicion, columna in enumerate(cursor.description):
        if columna[0] == "status":
            return posicion
    return None


def _wal_apartados(ruta: pathlib.Path) -> list[str]:
    """Nombres de los ``-wal`` de *ruta* que una versión anterior apartó con transacciones adentro.

    Uno vacío o con sólo el encabezado no guarda nada y no cuenta: frenar el arranque
    por él sería un bloqueo sin nada que rescatar. Sólo la carpeta inexistente es
    ausencia: un apartado que no se puede medir propaga y el llamador bloquea.
    """
    try:
        nombres = os.listdir(ruta.parent)
    except FileNotFoundError:
        return []
    return sorted(
        nombre
        for nombre in nombres
        if nombre.startswith(ruta.name + _SUFIJO_WAL_APARTADO)
        and os.stat(ruta.with_name(nombre)).st_size > _BYTES_ENCABEZADO_WAL
    )


def inspeccionar_base(ruta: pathlib.Path) -> InformeDeBase:
    """Inspecciona UNA base sin modificarla. Nunca lanza: clasifica."""
    try:
        apartados = _wal_apartados(ruta)
        if apartados:
            # La base puede abrir bien y no tener lo que se confirmó en ese WAL
            # (incluida una TX pendiente): ``OK`` o ``AUSENTE`` serían falsos verdes.
            return InformeDeBase(
                ruta=ruta,
                estado=ESTADO_ILEGIBLE,
                detalle=(
                    f"una versión anterior apartó trabajo en {', '.join(apartados)}; no lo borres: "
                    "se rescata con §2.1 de docs/operations/d01_cutover_base_de_coordinacion.md"
                ),
            )
        if not _presente(ruta):
            # Un ``-wal`` huérfano (restauración incompleta) puede contener commits
            # que nadie compuso todavía: no es «no hay base».
            if _presente(ruta.with_name(ruta.name + "-wal")):
                return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle="hay -wal sin su base")
            return InformeDeBase(ruta=ruta, estado=ESTADO_AUSENTE)
        firma_antes = _firma(ruta)
    except PermissionError as exc:
        return InformeDeBase(ruta=ruta, estado=ESTADO_SIN_PERMISO, detalle=str(exc))
    except OSError as exc:
        return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))
    try:
        conn = _abrir_solo_lectura(ruta)
    except PermissionError as exc:
        return InformeDeBase(ruta=ruta, estado=ESTADO_SIN_PERMISO, detalle=str(exc))
    except (sqlite3.Error, OSError, UnicodeError) as exc:
        return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))
    try:
        try:
            # Una sola transacción de lectura: todas las tablas se leen sobre la
            # MISMA instantánea (con WAL, sin esto cada SELECT podría ver un
            # commit distinto). La consulta trivial fuerza a SQLite a leer el
            # encabezado: un archivo corrupto o que no es SQLite falla acá.
            conn.execute("BEGIN")
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.DatabaseError as exc:
            return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))

        try:
            no_terminales = _pendientes_de_la_base(conn, ruta.name, time.time())
        except (_TablaAusenteError, _DatoInvalidoError) as exc:
            # Esquema desconocido o dato fuera de contrato ⇒ no se puede afirmar
            # que no hay trabajo pendiente. ILEGIBLE, que NO es admisible.
            return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))
        except sqlite3.Error as exc:
            # Un error de consulta es incertidumbre, no un cero.
            return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))
    finally:
        conn.close()

    try:
        firma_despues = _firma(ruta)
    except OSError as exc:
        return InformeDeBase(ruta=ruta, estado=ESTADO_ILEGIBLE, detalle=str(exc))
    if firma_despues != firma_antes:
        # Alguien escribió mientras se leía: lo leído no describe el estado
        # actual. Un proceso legado vivo es exactamente lo que el cutover en
        # frío excluye; acá se declara en vez de contarlo.
        return InformeDeBase(
            ruta=ruta,
            estado=ESTADO_ILEGIBLE,
            detalle="la base cambió durante el inventario (¿proceso legado vivo?)",
        )
    if no_terminales:
        return InformeDeBase(
            ruta=ruta,
            estado=ESTADO_PENDIENTE,
            detalle=f"{no_terminales} operación(es) no terminal(es)",
            operaciones_no_terminales=no_terminales,
        )
    return InformeDeBase(ruta=ruta, estado=ESTADO_OK)


def _medir_snapshots(directorio: pathlib.Path) -> tuple[int, int]:
    """Cuenta archivos y bytes bajo ``snapshots/`` SIN atravesar enlaces.

    Usa la primitiva link-aware (``tamano_de_arbol_propio``): ``rglob`` entra a
    un junction de Windows y contaría bytes ajenos como material de rollback.
    Un error de recorrido se PROPAGA: el inventario lo registra y deja de ser
    admisible (una raíz que cambia mientras se mide no está en frío).
    """
    if not _presente(directorio):
        return 0, 0
    total, archivos = tamano_de_arbol_propio(directorio)
    return archivos, total


def inventariar_raiz(raiz: pathlib.Path) -> InformeDeRaiz:
    """Inventaría una raíz legada conocida. Nunca lanza."""
    # ``_presente`` propaga todo OSError que no sea inexistencia: el llamador
    # lo registra como error y el inventario deja de ser admisible.
    if not _presente(raiz):
        return InformeDeRaiz(raiz=raiz, existe=False)
    # Una raíz que existe y NO es un directorio es un estado que nadie entiende.
    # No se deja la decisión a cómo cada plataforma reporta el stat de sus
    # hijos: en Windows ``archivo/locks.db`` da ``FileNotFoundError`` (no
    # ``NotADirectoryError``) y las bases se leerían «ausentes».
    if not stat.S_ISDIR(os.stat(raiz).st_mode):
        raise NotADirectoryError(f"la raíz legada no es un directorio: {raiz}")

    bases = tuple(inspeccionar_base(raiz / nombre) for nombre in (_ARCHIVO_LOCKS, _ARCHIVO_JOURNAL))
    snapshots, snapshots_bytes = _medir_snapshots(raiz / _SUBDIR_SNAPSHOTS)
    return InformeDeRaiz(
        raiz=raiz,
        existe=True,
        bases=bases,
        snapshots=snapshots,
        snapshots_bytes=snapshots_bytes,
    )


def inventariar_estado_legado(raices: tuple[pathlib.Path, ...]) -> InventarioLegado:
    """Inventaría todas las raíces legadas conocidas. Nunca lanza."""
    informes: list[InformeDeRaiz] = []
    errores: list[str] = []
    for raiz in raices:
        try:
            informes.append(inventariar_raiz(raiz))
        except OSError as exc:
            # No se puede afirmar nada sobre una raíz que no se pudo recorrer:
            # se registra como error y el inventario deja de ser admisible.
            errores.append(f"{raiz}: {exc}")
    return InventarioLegado(raices=tuple(informes), errores=tuple(errores))


class DestinoDeBackupOcupadoError(FileExistsError):
    """El destino del backup ya existe con contenido distinto: no se pisa.

    Un backup previo —de otra corrida, de otra raíz o de un proceso
    concurrente— es evidencia. Sobrescribirlo deja al operador creyendo tener
    dos copias cuando tiene una.
    """


def _etiqueta_de_raiz(raiz: pathlib.Path) -> str:
    """Nombre estable del subdirectorio de backup de *raiz*.

    Sale de la IDENTIDAD de la raíz (su ruta absoluta resuelta), no de su
    posición en el inventario: con un sufijo por orden de aparición, invertir
    la lista cruzaba el contenido de dos raíces homónimas entre corridas.
    """
    try:
        clave = str(raiz.resolve())
    except OSError:
        clave = str(raiz.absolute())
    # Sin ``normcase``: en un directorio NTFS sensible a mayúsculas ``Foo`` y ``foo``
    # son raíces distintas y no pueden compartir destino (rig D-01, R2c).
    # ``surrogateescape``: una ruta POSIX con bytes no UTF-8 se identifica por sus
    # bytes originales; las rutas UTF-8 válidas conservan la misma etiqueta.
    huella = hashlib.sha256(clave.encode("utf-8", errors="surrogateescape")).hexdigest()[:12]
    return f"{raiz.name}__{huella}"


def _reservar_destino(destino: pathlib.Path) -> None:
    """Reserva *destino* creándolo vacío con ``O_CREAT | O_EXCL`` (single-winner).

    Es la única primitiva que no reemplaza: dos backups concurrentes no pueden
    ganar ambos, y un archivo previo nunca se trunca. Lanza ``FileExistsError``.
    """
    destino.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(destino, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)


def _huella_logica(conn: sqlite3.Connection) -> str:
    """SHA-256 del volcado SQL: igualdad de CONTENIDO, no de bytes de página."""
    digest = hashlib.sha256()
    for linea in conn.iterdump():
        digest.update(linea.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _integridad_ok(ruta: pathlib.Path) -> bool:
    """``PRAGMA integrity_check`` de una base existente, sin modificarla."""
    try:
        conn = _abrir_solo_lectura(ruta)
    except (sqlite3.Error, OSError):
        return False
    try:
        fila = conn.execute("PRAGMA integrity_check").fetchone()
        return fila is not None and fila[0] == "ok"
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _huella_de(ruta: pathlib.Path) -> str | None:
    """Huella lógica de una base; ``None`` si no se puede leer completa."""
    try:
        conn = _abrir_solo_lectura(ruta)
    except (sqlite3.Error, OSError):
        return None
    try:
        return _huella_logica(conn)
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _backup_consistente(origen: pathlib.Path, destino: pathlib.Path) -> None:
    """Copia una base con la API de backup de SQLite (consistente, no bytes).

    1. Reserva el destino con ``O_EXCL``. Si ya existe y su contenido lógico es
       IDÉNTICO al del origen, es la misma copia (re-ejecución idempotente) y no
       se toca; si difiere —o está a medio escribir por otro proceso— se rechaza
       con :class:`DestinoDeBackupOcupadoError`. Nunca se sobrescribe.
    2. Compone el destino con ``Connection.backup`` desde una lectura consistente
       del origen (sólo lectura).
    3. Valida: ``integrity_check`` y huella lógica igual al origen. Si falla, se
       elimina SÓLO el archivo que esta llamada reservó (``O_EXCL`` prueba que es
       propio) y se lanza: un backup que no coincide parece prueba y no lo es.
    """
    try:
        _reservar_destino(destino)
    except FileExistsError as exc:
        # Misma huella lógica NO basta: una copia con índices dañados vuelca las
        # mismas filas. Se reutiliza sólo si además pasa ``integrity_check``.
        if _huella_de(destino) == _huella_de(origen) is not None and _integridad_ok(destino):
            return
        raise DestinoDeBackupOcupadoError(f"el destino del backup ya existe y difiere del origen: {destino}") from exc

    try:
        src = _abrir_solo_lectura(origen)
        try:
            dst = sqlite3.connect(destino)
            try:
                src.backup(dst)
                estado = dst.execute("PRAGMA integrity_check").fetchone()
                if estado is None or estado[0] != "ok":
                    raise sqlite3.DatabaseError(f"integrity_check del backup: {estado!r}")
                if _huella_logica(dst) != _huella_logica(src):
                    raise sqlite3.DatabaseError("el backup no coincide con el origen (huella lógica)")
            finally:
                dst.close()
        finally:
            src.close()
    except BaseException:
        destino.unlink(missing_ok=True)
        raise


def preservar_estado_legado(
    inventario: InventarioLegado,
    destino: pathlib.Path,
) -> tuple[pathlib.Path, ...]:
    """Preserva el estado legado en ``destino`` sin modificar el origen.

    Devuelve las rutas efectivamente copiadas. Es una operación EXPLÍCITA del
    operador: no corre en el arranque ni se ejecuta sola.

    Reglas duras:

    - una base ``ILEGIBLE``/``SIN_PERMISO`` NO se copia: copiar lo que no se
      pudo leer produciría un backup que parece prueba y no lo es;
    - una base ``PENDIENTE`` SÍ se copia (es justamente la evidencia que hay
      que conservar) pero el llamador debe haber hecho el HOLD antes;
    - **sólo bases**: ``snapshots/`` NO se copia (el inventario informa su
      cantidad y bytes para que el operador los preserve aparte);
    - nunca se borra ni se mueve el origen, y nunca se sobrescribe un destino.
    """
    copiadas: list[pathlib.Path] = []
    # R6/REV-05 + R7: dos raíces legadas se llaman igual en el caso normal
    # (``.skyclaw_backups`` de dos CWD). La etiqueta sale de la identidad de cada
    # raíz, así que no se pisan entre sí ni cambian con el orden del inventario.
    for raiz in inventario.raices:
        if not raiz.existe:
            continue
        etiqueta = _etiqueta_de_raiz(raiz.raiz)
        for base in raiz.bases:
            if base.estado in (ESTADO_AUSENTE, ESTADO_ILEGIBLE, ESTADO_SIN_PERMISO):
                continue
            relativa = base.ruta.relative_to(raiz.raiz)
            destino_base = destino / etiqueta / relativa
            _backup_consistente(base.ruta, destino_base)
            copiadas.append(destino_base)
            logger.info(
                "Estado legado preservado",
                extra={"origen": str(base.ruta), "destino": str(destino_base)},
            )
    return tuple(copiadas)
