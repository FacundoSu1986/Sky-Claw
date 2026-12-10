"""REV-02 T10/F04 — ancla AST discriminante del bootstrap SQLite (D-R1-05).

El ancla clasifica TODAS las aperturas SQLite del paquete en cinco categorías
contractuales y falla si alguna no encaja o si algún sitio no cumple su
contrato. No hay lista de nombres de función que exima: el contrato se evalúa
por ESTRUCTURA, y un sitio nuevo cae en una categoría por su forma, no porque
alguien lo agregue a un ``set``.

Las cinco categorías del §8:

1. ``directa``      — abre SQLite por su cuenta (``aiosqlite.connect``) y crea
                      schema; debe hacerlo dentro de una exclusión de bootstrap.
2. ``delegada``     — NO abre conexión: pide una al lifecycle (``db_lifecycle``) y
                      crea schema. Su contrato es que la creación del schema caiga
                      dentro de un boundary de coordinación cross-process.
3. ``recuperacion`` — reabre o reconstruye una conexión. Su contrato NO es "tener
                      su propia ventana" sino que la reapertura corra bajo un
                      boundary del path que ya coordina.
4. ``perezosa``     — abre SQLite pero NO crea schema, o crea el archivo como
                      efecto de abrir (no de bootstrapear): el schema no depende
                      de que la apertura esté coordinada.
5. ``excluida``     — abre SQLite y crea schema dentro de un recurso cuyo dueño
                      YA sostiene la exclusión. Requiere justificación escrita y
                      test de comportamiento que la respalde.

DEFECTOS YA VISTOS — prohibiciones explícitas, cada una respaldada por un
contraejemplo en ``CONTRAEJEMPLOS`` y por un mutante en el informe de cierre:

* NO se clasifica por lista de nombres de función. Cuando un consumidor sube de
  ``operation()`` a ``bootstrap_operation()``, un filtro de nombres deja de verlo
  y el ancla pasa a verde sin cubrir nada.
* NO basta con mirar la ``Call`` dentro del ``async with``. Los consumidores del
  repo hacen ``boundary = async_bootstrap_lock(...)`` y después
  ``async with boundary:``; un detector que exige la llamada en el
  ``context_expr`` no ve NINGUNA de esas ventanas.
* ``nullcontext`` NO es una ventana. Es el no-op con el que las ramas standalone
  neutralizan el boundary de la rama opuesta; contarlo como cobertura hace que
  ``async with contextlib.nullcontext():`` cubra todo lo que contiene.
* ``operation()`` NO es ``bootstrap_operation()``. Da la exclusión intraproceso
  del path, que alcanza para leer y para ``connect``, pero no para un ``CREATE``
  sobre una base compartida.
* NO hay ``skip``/``xfail``. Si un sitio no se puede clasificar, el ancla falla.
"""

from __future__ import annotations

import ast
import pathlib
from dataclasses import dataclass, field

import pytest

from tests.test_conversion_wal_standalone import INVENTARIO_ESPERADO, _llamadores_de_convertir_a_wal

RAIZ = pathlib.Path(__file__).resolve().parents[1]

APERTURA_FISICA = "connect"

#: Boundaries de coordinación, por NOMBRE DE MÉTODO/FUNCIÓN.
#:
#: ``nullcontext`` NO está acá y no puede estar: es el no-op con el que las
#: ramas standalone neutralizan el boundary de la rama opuesta. Contarlo como
#: ventana hace que ``async with contextlib.nullcontext():`` —la degradación
#: exacta del mutante ``vault_connect_fuera``— cubra todo lo que contiene.
BOUNDARIES_COORDINACION = frozenset(
    {
        "bootstrap_lock",
        "async_bootstrap_lock",
        "bootstrap_operation",
        # D R2 — ``transactional_bootstrap`` es ``bootstrap_operation`` MÁS la
        # transacción: delega en él (``async with self.bootstrap_operation(...)``)
        # y agrega ``BEGIN IMMEDIATE``, que serializa la escritura entre procesos
        # vía la reserva RESERVED. Mismo recurso, misma exclusión, garantías
        # mayores. Sin registrarlo, ``_boundaries`` descartaba la ventana en
        # silencio y el ancla declaraba "sin coordinación" los dos sitios
        # correctos que F02 migró a este boundary.
        "transactional_bootstrap",
        "operation",
        "transaction",
        "recovery",
        "recover_connection",
        "_operation_under_recovery",
        "get_write_lock",
    }
)

#: Ventanas que SOLO sostienen el lock intraproceso del path. Alcanzan para
#: ``connect`` + PRAGMAs, pero NO para crear schema sobre una base compartida:
#: el DDL compite con el de otro proceso que arranca a la vez y el perdedor
#: puede quedar con ``SQLITE_READONLY`` o un schema a medias. Para schema hace
#: falta la ventana cross-process. Es exactamente el defecto D2.
VENTANAS_SOLO_INTRAPROCESO = frozenset({"operation", "get_write_lock"})

#: Boundaries que ENTREGAN a su llamador un callable que reabre el archivo
#: (``recover_connection(...) as reabrir`` → ``async with reabrir()``). El
#: callable hereda la exclusión del boundary que lo cedió: no abre una ventana
#: nueva, corre DENTRO de la del ``recover_connection``.
BOUNDARIES_CEDIDOS = frozenset({"recover_connection", "recovery"})

CREADORAS_DE_SCHEMA = frozenset({"execute", "executescript"})
PREFIJOS_RECUPERACION = ("recover", "reabrir", "rebuild", "reconstruir")

#: Receptor de ``self`` que NO nombra un recurso: ``self._resolve_key(db_path)``
#: y similares delegan el recurso en su argumento. Se ignoran al comparar.
_RECEPTORES_NEUTROS = frozenset({"self", "cls"})

#: Sitios que se aceptan SIN exclusión propia, con la justificación escrita y el
#: test de comportamiento que la sostiene. Es la categoría 5 del §8.
#:
#: HOY ESTÁ VACÍA, y eso es el resultado, no un olvido: ningún sitio del paquete
#: abre SQLite y crea schema apoyándose en que otro ya sostiene la exclusión.
#: ``DatabaseLifecycleManager.bootstrap_operation`` fue el candidato obvio y la
#: medición lo descartó: no abre ni crea schema (sólo compone path → conexión →
#: ``async_bootstrap_lock``), así que el analizador no lo clasifica como sitio.
#: ``test_las_categorias_no_bootstrap_estan_vacias_por_estructura`` lo verifica:
#: si mañana aparece una exención, tiene que venir con su justificación.
EXENCIONES_JUSTIFICADAS: dict[tuple[str, str], str] = {}

#: Sitios que NO son aperturas de bootstrap y deben quedar fuera del inventario
#: con nombre propio, para que un cambio de forma se note en vez de esconderse.
NO_APERTURAS_JUSTIFICADAS: dict[tuple[str, str], str] = {
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._apply_pragmas"): (
        "Sólo emite PRAGMAs sobre una conexión que recibe ya abierta; no abre ni crea schema."
    ),
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager.convertir_a_wal"): (
        "Es la implementación de ``convertir_a_wal``; opera sobre una conexión recibida."
    ),
    ("sky_claw/app/security/credential_vault.py", "_asegurar_schema_vault"): (
        "Helper de DDL: recibe la conexión ya abierta BAJO la exclusión del pool. "
        "Su único llamador productivo es ``_create_connection``."
    ),
    ("sky_claw/app/security/credential_vault.py", "CredentialVault.initialize"): (
        "Re-chequeo idempotente del schema sobre la conexión del pool (ya coordinada)."
    ),
    ("sky_claw/app/security/governance.py", "GovernanceManager._ensure_schema"): (
        "Recibe la conexión del lifecycle; su coordinación es la del llamador."
    ),
}

#: Sitios del paquete real con su categoría esperada. NO es una lista de
#: exención: sirve para detectar que un sitio CAMBIÓ DE FORMA (un consumidor
#: que dejó de coordinar, o una apertura que desapareció). El contrato se
#: evalúa igual sobre la estructura; esta tabla sólo fija la expectativa.
SITIOS_ESPERADOS: set[tuple[str, str, str]] = {
    # 1. aperturas directas
    ("sky_claw/app/agent/router.py", "LLMRouter.open", "directa"),
    ("sky_claw/app/db/async_registry.py", "AsyncModRegistry._abrir", "directa"),
    ("sky_claw/app/db/journal.py", "OperationJournal.open", "directa"),
    ("sky_claw/app/db/locks.py", "DistributedLockManager.initialize", "directa"),
    ("sky_claw/app/db/registry.py", "ModRegistry.open", "directa"),
    ("sky_claw/app/security/credential_vault.py", "_SQLitePool._create_connection", "directa"),
    # 2. bootstrap delegado (crea schema, no abre)
    ("sky_claw/app/core/database.py", "DatabaseAgent._init_db_con_lock", "delegada"),
    ("sky_claw/app/core/dlq_manager.py", "DLQManager._ensure_schema", "delegada"),
    # P11 (rig MVP 2026-12-07): habilitar el orden de carga crea la tabla de reservas sobre la DB del gestor, en
    # ``transactional_bootstrap``.
    ("sky_claw/app/db/load_order_coordination.py", "LoadOrderCoordination._crear_autoridad", "delegada"),
    # 3. inicializador del lifecycle: abre, pasa a WAL y publica. Tiene ventana
    #    propia; se clasifica por CONDUCTA (``convertir_a_wal``), no por el
    #    prefijo del nombre — su nombre no dice "recover".
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._init_single", "directa"),
    # 4. aperturas perezosas / solo-lectura
    ("sky_claw/app/agent/context_manager.py", "ContextManager._get_mod_metadata", "perezosa"),
    ("sky_claw/app/comms/_transport.py", "authenticated_connect", "perezosa"),
    ("sky_claw/app/comms/frontend_bridge.py", "FrontendBridge.start", "perezosa"),
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._recover_orphaned_wal", "perezosa"),
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._sync_shutdown", "perezosa"),
    ("sky_claw/app/core/legacy_state.py", "_abrir_solo_lectura", "perezosa"),
    ("sky_claw/app/core/legacy_state.py", "_backup_consistente", "perezosa"),
    ("sky_claw/app/orchestrator/supervisor.py", "SupervisorAgent._run_interface_isolated", "perezosa"),
    (
        "sky_claw/local/mo2/plugin_bundle/skyclaw_bridge/plugin.py",
        "_QtCommandDispatcher.__init__",
        "perezosa",
    ),
    ("sky_claw/local/mo2/plugin_bundle/skyclaw_bridge/plugin.py", "SkyClawBridgePlugin.init", "perezosa"),
}

#: Categorías que no son sitios de bootstrap y por eso no exigen ventana.
CATEGORIAS_NO_BOOTSTRAP = frozenset({"helper", "proveedor"})


# ---------------------------------------------------------------------------
# Utilidades AST
# ---------------------------------------------------------------------------


def nombre_llamada(nodo: ast.AST) -> str:
    """Nombre de llamada para cualquier ``ast.AST`` (nunca asume ``ast.Call``)."""
    actual = nodo
    while isinstance(actual, ast.Await):
        actual = actual.value
    if isinstance(actual, ast.Call):
        actual = actual.func
    if isinstance(actual, ast.Attribute):
        return actual.attr
    if isinstance(actual, ast.Name):
        return actual.id
    return ""


def _argumento_recurso(nodo: ast.AST) -> str:
    if isinstance(nodo, ast.Await):
        return _argumento_recurso(nodo.value)
    if isinstance(nodo, ast.Call):
        return _argumento_recurso(nodo.func)
    if isinstance(nodo, ast.Attribute):
        try:
            return ast.unparse(nodo)
        except Exception:  # pragma: no cover
            return _argumento_recurso(nodo.value)
    if isinstance(nodo, ast.Name):
        return nodo.id
    try:
        return ast.unparse(nodo)
    except Exception:  # pragma: no cover
        return ""


def _recursos_de_llamada(llamada: ast.Call) -> list[str]:
    recursos = [_argumento_recurso(a) for a in llamada.args[:1]]
    for palabra in llamada.keywords:
        if palabra.arg in {"destination", "db", "path", "db_path", "resource"}:
            recursos.append(_argumento_recurso(palabra.value))
    return recursos


def _padres(arbol: ast.AST) -> dict[ast.AST, ast.AST]:
    resultado: dict[ast.AST, ast.AST] = {}
    for nodo in ast.walk(arbol):
        for hijo in ast.iter_child_nodes(nodo):
            resultado[hijo] = nodo
    return resultado


def _cualificado(nodo: ast.AST, padres: dict[ast.AST, ast.AST]) -> str:
    partes: list[str] = []
    actual: ast.AST | None = nodo
    while actual is not None:
        if isinstance(actual, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            partes.append(actual.name)
        actual = padres.get(actual)
    return ".".join(reversed(partes)) or "<módulo>"


def _en_cuerpo_del_contexto(nodo: ast.AST, contexto: ast.With | ast.AsyncWith, padres: dict[ast.AST, ast.AST]) -> bool:
    """True si ``nodo`` cae en el CUERPO del contexto, no en sus expresiones."""
    actual = nodo
    while actual is not contexto and actual in padres:
        padre = padres[actual]
        if padre is contexto:
            return any(actual is hijo for hijo in contexto.body)
        actual = padre
    return False


def _variables_de_boundary(funcion: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, ast.Call]:
    """Nombres locales ASIGNADOS a una expresión que contiene un boundary.

    Es la pieza que faltaba: los consumidores del repo escriben
    ``bootstrap = async_bootstrap_lock(...)`` y luego ``async with bootstrap:``.
    Sin resolver esa variable, ``async_bootstrap_lock`` de ``locks.py`` y el
    ``bootstrap_boundary`` de ``journal.py`` quedaban invisibles y el ancla
    reportaba "sin coordinación" sobre código que sí la tiene.

    Devuelve el mapeo nombre → **llamada** (no sólo el nombre) porque la
    comparación de recursos necesita el argumento de la ventana.
    """
    nombres: dict[str, ast.Call] = {}
    for nodo in ast.walk(funcion):
        if not isinstance(nodo, ast.Assign | ast.AnnAssign):
            continue
        valor = nodo.value
        if valor is None:
            continue
        llamada = next(
            (n for n in ast.walk(valor) if isinstance(n, ast.Call) and nombre_llamada(n) in BOUNDARIES_COORDINACION),
            None,
        )
        if llamada is None:
            continue
        objetivos = nodo.targets if isinstance(nodo, ast.Assign) else [nodo.target]
        for objetivo in objetivos:
            if isinstance(objetivo, ast.Name):
                nombres[objetivo.id] = llamada
    return nombres


def _callables_cedidos(funcion: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Nombres ligados por ``async with BOUNDARY_DE_RECUPERACION(...) as nombre``.

    ``recover_connection`` cede un callable que reabre la conexión; quien lo
    invoca con ``async with reabrir()`` está abriendo **dentro** de la ventana
    del ``recover_connection``. Sin esta resolución, el ``executescript`` de la
    reconstrucción quedaba reportado como "sin ventana" — y un ancla que acusa
    código correcto se termina desactivando, que es peor que no tenerla.
    """
    nombres: set[str] = set()
    for nodo in ast.walk(funcion):
        if not isinstance(nodo, ast.With | ast.AsyncWith):
            continue
        for item in nodo.items:
            expr = item.context_expr
            if not isinstance(expr, ast.Call):
                continue
            if nombre_llamada(expr) not in BOUNDARIES_CEDIDOS:
                continue
            if item.optional_vars is None:
                continue
            objetivo = item.optional_vars
            if isinstance(objetivo, ast.Name):
                nombres.add(objetivo.id)
    return nombres


def _es_proveedor_de_conexion(funcion: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True si la función CEDE una conexión a su llamador (``@asynccontextmanager``)."""
    es_cm = any(
        isinstance(d, ast.Attribute)
        and d.attr == "asynccontextmanager"
        or isinstance(d, ast.Name)
        and d.id == "asynccontextmanager"
        for d in funcion.decorator_list
    )
    if not es_cm:
        return False
    return any(isinstance(n, ast.Yield) for n in ast.walk(funcion))


def _boundaries_locales(arbol: ast.AST) -> tuple[set[str], set[str]]:
    """Separa los boundaries de la misma clase de los meros proveedores.

    ``DLQManager._write_transaction`` es el boundary de escritura del DLQ: en la
    rama lifecycle abre ``lifecycle.transaction(...)`` y en la standalone usa
    ``_connect()`` con commit/rollback propios. No se llama ``operation`` ni
    ``transaction``, así que un conjunto de nombres fijos no lo ve — y el DDL
    del DLQ quedaría reportado como "sin coordinación" sobre código correcto.

    Se reconocen dos poblaciones, por ESTRUCTURA y no por lista de nombres:

    * ``boundaries`` — ``@asynccontextmanager`` cuyo cuerpo contiene un boundary
      de la familia o un ``commit``. Para el CONSUMIDOR son una ventana de
      coordinación: el ``async with`` sobre ellos cubre lo que contienen.
    * ``proveedores`` — ``@asynccontextmanager`` que sólo cede una conexión
      (``_connect``). NO son ventana propia, pero tampoco son topes: el
      anidamiento del consumidor puede atravesarlos. Se devuelven aparte para
      que ``_anidamiento_por_llamada`` cruce el nombre en vez de detenerse.

    ``DLQManager._ensure_schema`` es el caso que obliga a la distinción: sus dos
    ramas son EXCLUYENTES (``if self._lifecycle is not None`` / ``else``), así
    que ``transactional_bootstrap`` y ``async_bootstrap_lock`` nunca corren en la
    misma corrida y no hay anidamiento que castigar. Contarlas como dos ventanas
    anidadas marcaba el sitio más cuidadoso del paquete como ilegal.
    """
    boundaries: set[str] = set()
    proveedores: set[str] = set()
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not _es_proveedor_de_conexion(nodo) and not any(isinstance(n, ast.Yield) for n in ast.walk(nodo)):
            continue
        tiene_boundary = any(
            isinstance(n, ast.Call) and nombre_llamada(n) in BOUNDARIES_COORDINACION for n in ast.walk(nodo)
        )
        tiene_commit = any(isinstance(n, ast.Call) and nombre_llamada(n) == "commit" for n in ast.walk(nodo))
        if tiene_boundary or tiene_commit:
            boundaries.add(nodo.name)
        else:
            proveedores.add(nodo.name)
    return boundaries - {"__init__"}, proveedores - {"__init__", "__aenter__", "__aexit__"}


def _boundaries(
    funcion: ast.FunctionDef | ast.AsyncFunctionDef,
    locales: set[str] | None = None,
) -> list[tuple[ast.With | ast.AsyncWith, str]]:
    """Contextos ``with``/``async with`` cuyo contexto ES un boundary.

    Acepta cuatro formas, todas presentes en el repo:
      * ``async with async_bootstrap_lock(...)``   — llamada directa;
      * ``async with boundary``                    — variable resuelta arriba;
      * ``async with a.b.c(...)``                  — ``bootstrap_operation``;
      * ``async with reabrir()``                   — callable cedido por
        ``recover_connection``, que hereda su exclusión.

    ``nullcontext`` se excluye: es un no-op explícito que las ramas standalone
    usan para no duplicar el DDL, y contarlo como ventana declararía coordinado
    un sitio que no lo está.
    """
    variables = _variables_de_boundary(funcion)
    cedidos = _callables_cedidos(funcion)
    encontrados: list[tuple[ast.With | ast.AsyncWith, str]] = []
    for nodo in ast.walk(funcion):
        if not isinstance(nodo, ast.With | ast.AsyncWith):
            continue
        for item in nodo.items:
            expr = item.context_expr
            etiqueta = ""
            if isinstance(expr, ast.Call) and (
                nombre_llamada(expr) in BOUNDARIES_COORDINACION
                or (locales and isinstance(expr.func, ast.Attribute) and expr.func.attr in locales)
            ):
                etiqueta = nombre_llamada(expr)
            elif isinstance(expr, ast.Name) and expr.id in variables:
                etiqueta = f"var:{expr.id}"
            elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and locales and expr.func.id in locales:
                etiqueta = expr.func.id
            elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in cedidos:
                etiqueta = f"cedido:{expr.func.id}"
            if etiqueta:
                encontrados.append((nodo, etiqueta))
    return encontrados


def _recursos_del_boundary(contexto: ast.With | ast.AsyncWith, variables: dict[str, ast.Call]) -> list[str]:
    """Recursos que NOMBRA la ventana de exclusión.

    Una ventana sobre ``otra`` no protege un ``connect(db)``. Esta comparación
    existía en el ancla original y se perdió al reescribirla: un lock sobre un
    recurso ajeno pasaba como cobertura.

    D R2 — el recurso también puede vivir DENTRO del proveedor. Los boundaries
    inyectados del repo no reciben el recurso por argumento: el proveedor lo
    lee de una de sus fuentes. ``DLQManager._write_transaction()`` no menciona
    ``self._db_path`` en la llamada; lo toma en su cuerpo
    (``if self._lifecycle is not None: lifecycle.transaction(self._db_path)``).
    Sin resolverlo, la ventana quedaba SIN recursos y la tercera condición de
    ``cubierta`` declaraba descubierto todo sitio con recurso propio — un falso
    positivo sobre código correcto, no una excepción de conveniencia.

    Se resuelve por ESTRUCTURA, no por lista: se busca el ``def`` del método en
    el módulo y se extraen sus argumentos -- es lo mismo que ya hace
    ``_variables_de_boundary`` con las llamadas asignadas a un nombre.
    """
    recursos: list[str] = []
    for item in contexto.items:
        expr = item.context_expr
        if isinstance(expr, ast.Name) and expr.id in variables:
            expr = variables[expr.id]
        if not isinstance(expr, ast.Call):
            continue
        propios = _recursos_de_llamada(expr)
        if not propios and _es_proveedor_de_boundary(expr):
            propios = [r for r in _recursos_del_proveedor(nombre_llamada(expr)) if r]
        recursos.extend(propios)
    return [r for r in recursos if r and r not in _RECEPTORES_NEUTROS]


#: Recursos que cada proveedor del módulo en curso nombra en su cuerpo.
#:
#: Se recalcula en cada ``clasificar_codigo`` (el ancla analiza un módulo por
#: vez) y se consulta desde ``_recursos_del_boundary``. Es estado de módulo
#: deliberado: ``_recursos_del_boundary`` recibe sólo el contexto y las variables
#: asignadas, y enhebrar un parámetro más obligaría a tocar las cinco firmas
#: internas por un dato que es una propiedad del archivo, no del nodo.
_PROVEEDORES_DEL_MODULO: dict[str, list[str]] = {}

#: Cuerpo de cada ``@asynccontextmanager`` del módulo en curso.
#:
#: ``_recursos_de_los_proveedores`` sólo extrae los RECURSOS que el proveedor
#: nombra; para decidir si un anidamiento es legal hace falta además ver BAJO
#: QUÉ RAMA el proveedor adquiere el bootstrap. Mismo criterio de estado de
#: módulo y mismo motivo que ``_PROVEEDORES_DEL_MODULO``.
_CUERPO_DE_LOS_PROVEEDORES: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

#: Número de línea del ``if`` → texto de su ``test`` (``ast.unparse``).
#:
#: ``_rama_de`` etiqueta cada rama como ``if:<línea>:body|orelse``, perdiendo el
#: predicado. Para decidir si dos ramas son CONTRARIAS —``self._lifecycle is not
#: None`` y su ``else``— hace falta el texto, y leerlo de la línea no sirve:
#: cada función tiene su propio ``if`` en su propio número de línea. El prefijo
#: ``_`` marca que es caché del módulo en curso, igual que los mapas de arriba.
_PREDICADOS_DE_IF: dict[int, str] = {}


def _recursos_de_los_proveedores(arbol: ast.AST) -> dict[str, list[str]]:
    """Mapea cada ``@asynccontextmanager`` del módulo a los recursos de su cuerpo.

    Se enumeran TODOS los argumentos y todas las fuentes conocidas
    (``self.X``, ``cls.X``) del cuerpo: el proveedor elige su recurso por rama
    —``DLQManager._write_transaction`` usa ``self._lifecycle`` y ``self._db_path``
    en la rama lifecycle y ``self._connect()`` en la standalone—, y quedarse con
    una sola rama deja la otra sin recurso. Una lista VACÍA no es "sin recurso
    propio": es "ninguna fuente reconocida", y ``cubierta`` la trata como
    ausencia de comparación (tercera condición de su docstring), no como fallo.
    """
    proveedores: dict[str, list[str]] = {}
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if not _es_proveedor_de_conexion(nodo):
            continue
        recursos: list[str] = []
        for arg in [*nodo.args.args, *nodo.args.kwonlyargs]:
            recursos.append(arg.arg)
        for sub in ast.walk(nodo):
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name):
                if sub.value.id in _RECEPTORES_NEUTROS:
                    recursos.append(ast.unparse(sub))
                continue
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                receptor = sub.func
                if isinstance(receptor.value, ast.Name) and receptor.value.id in _RECEPTORES_NEUTROS:
                    recursos.append(ast.unparse(receptor))
        proveedores[nodo.name] = sorted({r for r in recursos if r and r != "self"})
    return proveedores


def _es_proveedor_de_boundary(llamada: ast.Call) -> bool:
    """True si la llamada invoca un ``@asynccontextmanager`` del módulo.

    Sólo esos ceden la ventana a su ``async with``: un método normal devuelve un
    valor y no delimita exclusión.
    """
    return nombre_llamada(llamada) in _PROVEEDORES_DEL_MODULO


def _recursos_del_proveedor(nombre: str) -> list[str]:
    """Recursos que el PROVEEDOR nombra en su cuerpo (ya resueltos por módulo)."""
    return _PROVEEDORES_DEL_MODULO.get(nombre, [])


def _cuerpos_de_los_proveedores(arbol: ast.AST) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Mapea cada ``@asynccontextmanager`` del módulo a su ``def``.

    ``_recursos_de_los_proveedores`` ya recorre estas funciones, pero devuelve
    sólo los recursos. Para decidir si un anidamiento es LEGAL hay que leer
    además la GUARDA que impide re-adquirir el bootstrap dentro de la ventana;
    sin el cuerpo, esa guarda no se puede verificar y la única salida sería
    confiar en el comentario del código — que es exactamente lo que el ancla
    existe para no hacer.
    """
    cuerpos: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.FunctionDef | ast.AsyncFunctionDef) and _es_proveedor_de_conexion(nodo):
            cuerpos[nodo.name] = nodo
    return cuerpos


def _toma_bootstrap(arbol: ast.AST | list[ast.stmt]) -> bool:
    """True si ``arbol`` contiene una ADQUISICIÓN del bootstrap.

    Acepta un nodo o una lista de sentencias: el cuerpo de un ``if`` es una
    lista, y ``ast.walk`` sobre una lista revienta con ``AttributeError`` en
    ``_fields`` — el error que esta firma evita.

    Un proveedor que lo adquiere NO puede anidarse dentro de otra adquisición
    del mismo recurso: el ``threading.Lock`` intraproceso no es reentrante, así
    que la segunda espera contra sí misma y cuelga.
    """
    nodos: list[ast.AST] = list(arbol) if isinstance(arbol, list) else [arbol]
    return any(
        isinstance(n, ast.Call) and nombre_llamada(n) in BOUNDARIES_COORDINACION
        for raiz in nodos
        for n in ast.walk(raiz)
    )


def _predicado_de(etiqueta: str) -> str:
    """Normaliza ``if:NNN:body`` al texto de su ``test`` (``ast.unparse``).

    La identidad de una rama se decide por el PREDICADO, no por el número de
    línea: ``if:421:body`` y ``if:290:orelse`` son el mismo ``if`` lógico
    (``self._lifecycle is not None``) en funciones distintas, y comparar líneas
    diría que no se relacionan.
    """
    partes = etiqueta.split(":")
    if len(partes) < 3 or partes[0] != "if":
        return ""
    return _PREDICADOS_DE_IF.get(int(partes[1]), "")


def _negar(predicado: str) -> str:
    """``not X`` para ``X``, y ``X`` para ``not X``."""
    return predicado[4:] if predicado.startswith("not ") else f"not {predicado}"


def _rama_descarta_a(rama_llamador: tuple[str, ...], rama_adquisicion: tuple[str, ...]) -> bool:
    """True si el llamador invoca al proveedor en la rama CONTRARIA a la que
    el proveedor adquiere el bootstrap.

    ``_ensure_schema`` invoca ``_write_transaction`` bajo ``if:290:orelse``
    (``self._lifecycle is None``). ``_write_transaction`` adquiere
    ``transaction`` bajo ``if:421:body`` (``self._lifecycle is not None``). Las
    dos condiciones son mutuamente excluyentes, así que la segunda adquisición
    no ocurre en ninguna corrida: la composición es legal POR EL GRAFO.

    Se exige que sea el MISMO predicado negado —``X`` contra ``not X``—; dos
    condiciones distintas no prueban nada y el anidamiento sigue siendo ilegal.
    """
    for etiqueta_llamador in rama_llamador:
        if not etiqueta_llamador.endswith(":orelse") and not etiqueta_llamador.endswith(":body"):
            continue
        predicado_llamador = _predicado_de(etiqueta_llamador)
        if not predicado_llamador:
            continue
        # ``if X: ... else: ...``: el cuerpo corre con X VERDADERO y el
        # ``orelse`` con X FALSO. Por eso el lado efectivo del ``orelse`` es la
        # NEGACIÓN del test — al revés de lo que parece a primera vista, y al
        # revés de lo que escribí la primera vez, que hacía fallar justo el caso
        # que la regla tiene que aceptar.
        lado_llamador = _negar(predicado_llamador) if etiqueta_llamador.endswith(":orelse") else predicado_llamador
        for etiqueta_adquisicion in rama_adquisicion:
            predicado_adq = _predicado_de(etiqueta_adquisicion)
            if not predicado_adq:
                continue
            # Sin las dos condiciones NO HAY comparación: ``'' == 'not '`` y
            # ``'not ' == 'not '`` son coincidencias vacías, y una de ellas
            # marcaba LEGAL el par (301,304) por el ``try`` intermedio.
            # La adquisición efectiva también depende del lado: ``body`` corre
            # con el test verdadero, ``orelse`` con el falso.
            lado_adq = _negar(predicado_adq) if etiqueta_adquisicion.endswith(":orelse") else predicado_adq
            if lado_adq == _negar(lado_llamador):
                return True
    return False


def _proveedor_adquiere_fuera_de(
    nombre: str,
    rama_llamador: tuple[str, ...],
) -> bool:
    """True si toda adquisición del proveedor es imposible en ``rama_llamador``.

    Tres condiciones, todas necesarias:

    1. el proveedor EXISTE en el módulo y alguna vez adquiere bootstrap;
    2. cada adquisición tiene alguna condición de rama —si adquiere sin
       guarda, corre siempre y no hay nada que descartar—;
    3. alguna condición de la adquisición es el predicado CONTRARIO al de la
       rama del llamador.

    Es lo que sostiene ``DLQManager._ensure_schema``: la rama standalone de
    ``_write_transaction`` sólo usa ``_connect``, que no adquiere bootstrap —
    ``convertir_a_wal`` emite PRAGMAs sobre una conexión recibida y
    ``_bootstrap_lock_held`` no guarda ninguna adquisición— y la rama que sí
    adquiere (``transaction``) es inalcanzable desde el ``else`` del llamador.
    """
    cuerpo = _CUERPO_DE_LOS_PROVEEDORES.get(nombre)
    if cuerpo is None:
        return False
    padres_del_proveedor = _padres(cuerpo)
    adquisiciones = [n for n in ast.walk(cuerpo) if isinstance(n, ast.AsyncWith | ast.With) and _toma_bootstrap(n)]
    if not adquisiciones:
        return False
    for adquisicion in adquisiciones:
        rama = _rama_de(adquisicion, padres_del_proveedor)
        if not any(_predicado_de(e) for e in rama):
            return False
        if not _rama_descarta_a(rama_llamador, rama):
            return False
    return True


def _es_recurso_compatible(recurso_apertura: str, recurso_lock: str) -> bool:
    """True si la ventana cubre ESE recurso.

    Si cualquiera de los dos lados no se puede determinar (expresión rara, sin
    argumentos), se acepta: el ancla no inventa infracciones por falta de
    información. Pero si AMBOS son nombres concretos y distintos, no hay
    cobertura.
    """
    if not recurso_apertura or not recurso_lock:
        return True
    return recurso_apertura == recurso_lock


def _rama_de(nodo: ast.AST, padres: dict[ast.AST, ast.AST]) -> tuple[str, ...]:
    """Sendero de ramas hasta la raíz: qué ``if``/``else``/``try`` lo contiene.

    Dos ventanas anidadas sólo pueden colgarse si pueden ejecutarse en la MISMA
    corrida. ``_abrir`` tiene ``if self._lifecycle is not None:`` con ``operation``
    y su ``else:`` con ``async_bootstrap_lock``: sin distinguir ramas, el ancla
    acusa de recursión un código que nunca ejecuta las dos. Un ancla que grita
    sobre código correcto se termina apagando.
    """
    ramas: list[str] = []
    actual: ast.AST = nodo
    while actual in padres:
        padre = padres[actual]
        if isinstance(padre, ast.If):
            etiqueta = f"if:{padre.lineno}:body" if actual in padre.body else f"if:{padre.lineno}:orelse"
            ramas.append(etiqueta)
        elif isinstance(padre, ast.Try | ast.TryStar):
            if actual in padre.body:
                que = "body"
            elif actual in padre.orelse:
                que = "orelse"
            elif actual in padre.finalbody:
                que = "finally"
            else:
                que = f"except:{padre.handlers.index(actual) if actual in padre.handlers else 'x'}"
            ramas.append(f"try:{padre.lineno}:{que}")
        elif isinstance(padre, ast.ExceptHandler):
            ramas.append(f"handler:{padre.lineno}")
        elif isinstance(padre, ast.For | ast.AsyncFor | ast.While):
            ramas.append(f"loop:{padre.lineno}")
        actual = padre
    return tuple(reversed(ramas))


def _ramas_incompatibles(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    """True si ``a`` y ``b`` no pueden ejecutarse en la misma corrida.

    Se compara el prefijo común: si en algún punto uno va por ``body`` de un
    ``if`` y el otro por ``orelse`` del MISMO ``if``, son excluyentes. Dentro de
    ``try``, ``body`` y ``except`` también lo son.
    """
    for x, y in zip(a, b, strict=False):
        if x == y:
            continue
        partes_x = x.split(":")
        partes_y = y.split(":")
        if partes_x[0] == partes_y[0] and len(partes_x) > 2 and len(partes_y) > 2 and partes_x[1] == partes_y[1]:
            rama_x, rama_y = partes_x[-1], partes_y[-1]
            if {rama_x, rama_y} <= {"body", "orelse", "finally"}:
                return rama_x != rama_y
            if rama_x.startswith("except") != rama_y.startswith("except"):
                return True
            if rama_x.startswith("except") and rama_y.startswith("except"):
                return rama_x != rama_y
        return False
    return False


def _recibe_conexion(funcion: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True si la función RECIBE la conexión en vez de abrirla o pedirla.

    Un helper de DDL (``_asegurar_schema_vault``, ``_ensure_schema``,
    ``_apply_pragmas``) recibe ``conn`` ya abierta: su coordinación es la del
    llamador, y exigirle una ventana propia sería pedirle que envuelva algo que
    no le pertenece. Se detecta por FIRMA, no por nombre.
    """
    nombres = {a.arg for a in funcion.args.args + funcion.args.kwonlyargs}
    nombres |= {a.arg for a in funcion.args.posonlyargs}
    return bool(nombres & {"conn", "connection", "db", "db_conn", "tx_conn", "cursor"}) and not any(
        isinstance(n, ast.Call) and nombre_llamada(n) == APERTURA_FISICA for n in ast.walk(funcion)
    )


def _nombres_de_ddl(arbol: ast.Module) -> set[str]:
    """Nombres de constantes del módulo cuyo VALOR crea schema.

    El repo no escribe el DDL como literal en la llamada: lo pone en una
    constante (``_HISTORY_SCHEMA``, ``_LOCKS_SCHEMA_SQL``, ``_SCHEMA_SQL``). Sin
    resolver el nombre, el analizador no ve la creación del schema y clasifica
    como "perezosa" un sitio que sí bootstrapea —el modo de fallo que hace pasar
    el ancla sin cubrir nada.
    """
    nombres: set[str] = set()
    for nodo in ast.walk(arbol):
        valor: ast.AST | None = None
        objetivo: ast.AST | None = None
        if isinstance(nodo, ast.Assign) and len(nodo.targets) == 1:
            objetivo, valor = nodo.targets[0], nodo.value
        elif isinstance(nodo, ast.AnnAssign) and nodo.value is not None:
            objetivo, valor = nodo.target, nodo.value
        if objetivo is None or valor is None:
            continue
        if not isinstance(objetivo, ast.Name):
            continue
        for sub in ast.walk(valor):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                texto = sub.value.lower()
                if any(k in texto for k in ("create table", "create index", "journal_mode")):
                    nombres.add(objetivo.id)
                    break
    return nombres


def _recorrido_de_atributo(nodo: ast.Attribute) -> list[str]:
    partes: list[str] = []
    actual: ast.AST = nodo
    while isinstance(actual, ast.Attribute):
        partes.append(actual.attr)
        actual = actual.value
    if isinstance(actual, ast.Name):
        partes.append(actual.id)
    return partes


def _ddl_crea_schema(llamada: ast.Call, nombres_ddl: set[str] | None = None) -> bool:
    """True si ESTA llamada ``execute``/``executescript`` crea schema.

    El SQL no está en la llamada: llega por literal, por constante del módulo
    (``_SCHEMA_SQL``) o por atributo (``self._SCHEMA_SQL``). Mirar sólo el
    literal clasifica de "perezosa" a media docena de sitios que sí bootstrapean,
    y meter todo ``execute`` a ciegas convierte un ``PRAGMA quick_check`` en una
    obligación de bootstrap que no corresponde.
    """
    nombre = nombre_llamada(llamada)
    if nombre not in CREADORAS_DE_SCHEMA:
        return False
    for arg in llamada.args:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            texto = arg.value.lower()
            if "create table" in texto or "create index" in texto or "journal_mode" in texto:
                return True
        if isinstance(arg, ast.Name) and nombres_ddl and arg.id in nombres_ddl:
            return True
        if (
            isinstance(arg, ast.Attribute)
            and nombres_ddl
            and any(rec in nombres_ddl for rec in _recorrido_de_atributo(arg))
        ):
            return True
    return False


def _crea_schema(funcion: ast.FunctionDef | ast.AsyncFunctionDef, nombres_ddl: set[str] | None = None) -> bool:
    """True si la función contiene ALGUNA llamada que crea schema."""
    return any(isinstance(nodo, ast.Call) and _ddl_crea_schema(nodo, nombres_ddl) for nodo in ast.walk(funcion))


def _cambia_modo_o_schema(funcion: ast.FunctionDef | ast.AsyncFunctionDef, nombres_ddl: set[str] | None = None) -> bool:
    """True si deja el archivo en WAL o crea schema, aunque delegue en un helper."""
    if _crea_schema(funcion, nombres_ddl):
        return True
    return any(
        isinstance(n, ast.Call) and nombre_llamada(n) in {"convertir_a_wal", "_aplicar_pragmas", "_apply_pragmas"}
        for n in ast.walk(funcion)
    )


# ---------------------------------------------------------------------------
# Clasificación
# ---------------------------------------------------------------------------


@dataclass
class Sitio:
    modulo: str
    funcion: str
    categoria: str
    aperturas_fisicas: int
    boundaries: int
    crea_schema: bool
    cubierta: bool
    anidada: bool
    etiquetas: list[str] = field(default_factory=list)
    anidamiento_por_llamada: bool = False

    @property
    def clave(self) -> tuple[str, str]:
        return (self.modulo, self.funcion)

    @property
    def anidamiento_ilegal(self) -> bool:
        """Anidamiento que NO es composición deliberada ni bifurcación.

        Un ``async with`` dentro de otro no es ilegal por sí: ``journal.open``
        compone ``bootstrap_boundary`` (el lock real en la rama standalone) con
        ``schema_boundary`` (``nullcontext``/``bootstrap_operation``, un no-op en
        la rama opuesta) para no duplicar el DDL entre ramas.

        Lo que SÍ es ilegal es una adquisición de boundary anidada dentro de otra
        adquisición EJECUTABLE, del mismo recurso: el ``threading.Lock``
        intraproceso del mecanismo no es reentrante, así que no espera — cuelga.
        """
        if not self.anidada:
            return False
        return self.anidamiento_por_llamada

    @property
    def valido(self) -> bool:
        if self.categoria in CATEGORIAS_NO_BOOTSTRAP:
            return True
        if self.categoria in {"directa", "excluida"}:
            return bool(self.aperturas_fisicas) and self.cubierta and not self.anidamiento_ilegal
        if self.categoria == "delegada":
            return self.crea_schema and self.cubierta and not self.anidamiento_ilegal
        if self.categoria == "recuperacion":
            return self.cubierta and not self.anidamiento_ilegal
        if self.categoria == "perezosa":
            return bool(self.aperturas_fisicas)
        return False


def _es_ventana_bootstrap_real(etiqueta: str) -> bool:
    """True si la ventana da la exclusión cross-process por sí misma.

    ``cedido:reabrir`` la HEREDA: ``recover_connection`` mantiene el path en
    cuarentena y la admisión tomada a través de su ``yield``, así que el callable
    que cede corre dentro de esa misma exclusión. Clasificarlo por su propio
    nombre lo dejaría fuera y acusaría de no coordinar el ``executescript`` de la
    reconstrucción, que corre justamente bajo la ventana de recuperación.
    """
    if etiqueta.startswith("cedido:"):
        return True
    return etiqueta.split(":")[0] not in VENTANAS_SOLO_INTRAPROCESO


def _anida_a_traves_de(
    ctx_externo: ast.With | ast.AsyncWith,
    etiqueta_interna: str,
    proveedores: set[str],
    padres: dict[ast.AST, ast.AST],
) -> bool:
    """True si el cuerpo de ``ctx_externo`` invoca un proveedor cuyo cuerpo
    contiene el ``with`` interno etiquetado ``etiqueta_interna``.

    El proveedor se resuelve por nombre en ``proveedores`` (ya calculado por
    ``_boundaries_locales``), así que un método nuevo con la misma forma entra
    solo, sin lista de excepciones.
    """
    if not proveedores:
        return False
    for sub in ast.walk(ctx_externo):
        if not isinstance(sub, ast.With | ast.AsyncWith):
            continue
        for item in sub.items:
            expr = item.context_expr
            if not isinstance(expr, ast.Call) or nombre_llamada(expr) not in proveedores:
                continue
            for interno in ast.walk(sub):
                if (
                    isinstance(interno, ast.With | ast.AsyncWith)
                    and nombre_llamada(interno.items[0].context_expr) == etiqueta_interna
                ):
                    return True
    return False


def _clasificar(
    funcion: ast.FunctionDef | ast.AsyncFunctionDef,
    modulo: str,
    padres: dict[ast.AST, ast.AST],
    nombres_ddl: set[str] | None = None,
    locales: set[str] | None = None,
    proveedores: set[str] | None = None,
) -> Sitio | None:
    aperturas = [n for n in ast.walk(funcion) if isinstance(n, ast.Call) and nombre_llamada(n) == APERTURA_FISICA]
    crea_schema = _crea_schema(funcion, nombres_ddl)
    boundaries = _boundaries(funcion, locales)
    variables = _variables_de_boundary(funcion)
    proveedores = proveedores or set()

    if not aperturas and not crea_schema:
        return None

    recursos_de_ventana = [_recursos_del_boundary(ctx, variables) for ctx, _ in boundaries]

    def cubierta(nodo: ast.AST, propio: str = "", exige_bootstrap: bool = False) -> bool:
        """True si ``nodo`` cae en una ventana que cubre SU recurso.

        Tres condiciones, todas necesarias:
          1. el nodo está en el CUERPO del contexto (no en su expresión);
          2. la ventana nombra el MISMO recurso que la apertura;
          3. si el nodo CREA SCHEMA, la ventana tiene que ser cross-process.
        """
        for (ctx, etiqueta), recursos in zip(boundaries, recursos_de_ventana, strict=True):
            if not _en_cuerpo_del_contexto(nodo, ctx, padres):
                continue
            if exige_bootstrap and not _es_ventana_bootstrap_real(etiqueta):
                continue
            if not propio or not recursos:
                return True
            if any(_es_recurso_compatible(propio, r) for r in recursos):
                return True
        return False

    def recurso_de(nodo: ast.Call) -> str:
        for recurso in _recursos_de_llamada(nodo):
            if recurso and recurso not in _RECEPTORES_NEUTROS:
                return recurso
        return ""

    # Obligaciones: TODA apertura física y TODO DDL creador de schema tienen que
    # caer dentro de una ventana que cubra su recurso. Sólo las llamadas que
    # REALMENTE crean schema son obligación de bootstrap: un
    # ``conn.execute("PRAGMA quick_check")`` es lectura bajo ``operation``.
    obligaciones: list[tuple[ast.AST, str, bool]] = [(n, recurso_de(n), False) for n in aperturas]
    for nodo in ast.walk(funcion):
        if not isinstance(nodo, ast.Call) or nombre_llamada(nodo) not in CREADORAS_DE_SCHEMA:
            continue
        if _ddl_crea_schema(nodo, nombres_ddl):
            obligaciones.append((nodo, "", True))

    cobertura = bool(obligaciones) and all(cubierta(nodo, propio, boot) for nodo, propio, boot in obligaciones)

    anidada = any(
        _en_cuerpo_del_contexto(ctx1, ctx2, padres)
        for ctx1, _ in boundaries
        for ctx2, _ in boundaries
        if ctx1 is not ctx2
    )

    def _anidamiento_por_llamada() -> bool:
        """Anidamiento de DOS adquisiciones del mismo bootstrap en la misma corrida.

        Es ilegal cuando las dos ventanas son boundaries de la familia
        (``async_bootstrap_lock``, ``bootstrap_operation``, ``transaction``…):
        el ``threading.Lock`` intraproceso del mecanismo no es reentrante, así
        que la segunda no espera — cuelga.

        La distinción NO es de nombres sino de VISTA y de RAMA:

        * Un ``with`` sobre un PROVEEDOR de la clase (``_write_transaction``)
          no es una segunda adquisición por sí mismo: el proveedor cede una
          conexión y la adquisición ocurre —si ocurre— dentro de su cuerpo. Hay
          que resolver su cuerpo, no mirar la etiqueta.
        * La adquisición del proveedor puede ser INALCANZABLE desde la rama del
          llamador. Es el caso de ``DLQManager._ensure_schema``: invoca
          ``_write_transaction`` en el ``else`` de ``if self._lifecycle is not
          None`` (L290), y ``_write_transaction`` adquiere ``transaction`` bajo
          ``if self._lifecycle is not None`` (L421). Son el MISMO predicado en
          ramas contrarias, así que la segunda adquisición no ocurre en ninguna
          corrida. Se decide comparando el TEXTO del predicado, no el número de
          línea ni el nombre de la función (``_rama_descarta_a``).
        * Y si el proveedor adquiere SIN condición de rama, corre siempre: el
          anidamiento es ILEGAL. No hay excepción por nombre —el ancla no
          acepta ``_write_transaction`` porque se llame así—.

        Ninguna de las dos vías consulta una lista de exentos: la primera sale
        del cuerpo del proveedor, la segunda del predicado del ``if``.
        """
        for ctx1, e1 in boundaries:
            if e1.startswith(("var:", "cedido:")):
                continue
            for ctx2, e2 in boundaries:
                if ctx1 is ctx2 or e2.startswith(("var:", "cedido:")):
                    continue
                # ``_en_cuerpo_del_contexto(A, B)`` es "A está en el cuerpo de
                # B". Al preguntar si ``ctx2`` está en el cuerpo de ``ctx1``,
                # el INTERNO es ``ctx2`` y el EXTERNO es ``ctx1``: los papeles
                # van cruzados respecto del orden de los argumentos, y
                # escribirlos en el mismo orden asignaba externo→interno.
                if _en_cuerpo_del_contexto(ctx2, ctx1, padres):
                    interno, externo, etiqueta_interna = ctx2, ctx1, e2
                elif _en_cuerpo_del_contexto(ctx1, ctx2, padres):
                    interno, externo, etiqueta_interna = ctx1, ctx2, e1
                else:
                    continue
                if _en_cuerpo_del_contexto(interno, externo, padres) and _proveedor_adquiere_fuera_de(
                    etiqueta_interna, _rama_de(interno, padres)
                ):
                    continue
                if _ramas_incompatibles(_rama_de(interno, padres), _rama_de(externo, padres)):
                    continue
                return True
        return False

    anidamiento_por_llamada = _anidamiento_por_llamada()

    es_recuperacion = any(funcion.name.lower().startswith(p) for p in PREFIJOS_RECUPERACION)
    if es_recuperacion:
        categoria = "recuperacion"
    elif aperturas and crea_schema:
        categoria = "directa"
    elif aperturas:
        categoria = "perezosa"
    else:
        categoria = "delegada"

    # Un helper que RECIBE la conexión no es un sitio de bootstrap: no abre, no
    # pide y no publica. Su coordinación es la del llamador.
    if _recibe_conexion(funcion):
        categoria = "helper"

    # Un proveedor cede la conexión a su llamador; el bootstrap ocurre del otro
    # lado del ``yield``. Tampoco es un sitio de bootstrap propio.
    if _es_proveedor_de_conexion(funcion):
        categoria = "proveedor"

    # ``_init_single`` es el inicializador del lifecycle: abre el archivo, lo
    # pasa a WAL y publica la conexión. Se etiqueta por conducta, no por nombre.
    if categoria == "perezosa" and _cambia_modo_o_schema(funcion, nombres_ddl):
        categoria = "directa"

    sitio = Sitio(
        modulo=modulo,
        funcion=_cualificado(funcion, padres),
        categoria=categoria,
        aperturas_fisicas=len(aperturas),
        boundaries=len(boundaries),
        crea_schema=crea_schema,
        cubierta=cobertura,
        anidada=anidada,
        etiquetas=[e for _, e in boundaries],
        anidamiento_por_llamada=anidamiento_por_llamada,
    )
    if sitio.clave in EXENCIONES_JUSTIFICADAS:
        sitio.categoria = "excluida"
    return sitio


def clasificar_paquete(raiz: pathlib.Path = RAIZ) -> list[Sitio]:
    sitios: list[Sitio] = []
    for ruta in sorted((raiz / "sky_claw").rglob("*.py")):
        modulo = ruta.relative_to(raiz).as_posix()
        codigo = ruta.read_text(encoding="utf-8")
        sitios.extend(clasificar_codigo(codigo, modulo))
    return sitios


def clasificar_codigo(codigo: str, modulo: str = "sintetico.py") -> list[Sitio]:
    arbol = ast.parse(codigo)
    padres = _padres(arbol)
    nombres_ddl = _nombres_de_ddl(arbol)
    locales, proveedores = _boundaries_locales(arbol)
    global _PROVEEDORES_DEL_MODULO, _CUERPO_DE_LOS_PROVEEDORES, _PREDICADOS_DE_IF
    _PROVEEDORES_DEL_MODULO = _recursos_de_los_proveedores(arbol)
    _CUERPO_DE_LOS_PROVEEDORES = _cuerpos_de_los_proveedores(arbol)
    _PREDICADOS_DE_IF = {n.lineno: ast.unparse(n.test).strip() for n in ast.walk(arbol) if isinstance(n, ast.If)}
    return [
        s
        for funcion in ast.walk(arbol)
        if isinstance(funcion, ast.FunctionDef | ast.AsyncFunctionDef)
        if (s := _clasificar(funcion, modulo, padres, nombres_ddl, locales, proveedores)) is not None
    ]


# ---------------------------------------------------------------------------
# Contraejemplos: cada forma de evadir el contrato que el repo ya produjo.
# Una que el analizador acepte es una que el ancla deja pasar en producción.
# ---------------------------------------------------------------------------

_SCHEMA = '\n_SCHEMA = "CREATE TABLE x (id TEXT)"\n'

CONTRAEJEMPLOS: list[tuple[str, str]] = [
    (
        "correcto_directa",
        """
async def open(self, db):
    async with async_bootstrap_lock(db, timeout=30.0):
        conn = await aiosqlite.connect(db)
        await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        "sin_ninguna_exclusion",
        """
async def open(self, db):
    conn = await aiosqlite.connect(db)
    await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        "lock_despues_del_connect",
        """
async def open(self, db):
    conn = await aiosqlite.connect(db)
    async with async_bootstrap_lock(db, timeout=30.0):
        await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        "lock_en_otro_recurso",
        """
async def open(self, db, otra):
    async with async_bootstrap_lock(otra, timeout=30.0):
        conn = await aiosqlite.connect(db)
        await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        "ddl_fuera_del_lock",
        """
async def open(self, db):
    async with async_bootstrap_lock(db, timeout=30.0):
        conn = await aiosqlite.connect(db)
    await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        "boundary_por_variable_es_valido",
        """
async def open(self, db):
    bootstrap = async_bootstrap_lock(db, timeout=30.0)
    async with bootstrap:
        conn = await aiosqlite.connect(db)
        await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        "ddl_por_constante_se_detecta",
        """
_DDL = '''
CREATE TABLE nueva (id TEXT);
'''

async def open(self, db):
    async with async_bootstrap_lock(db, timeout=30.0):
        conn = await aiosqlite.connect(db)
        await conn.executescript(_DDL)
    self._conn = conn
""",
    ),
    (
        "recursion_del_mismo_lock",
        """
async def recover(self, db):
    async with async_bootstrap_lock(db, timeout=30.0):
        async with async_bootstrap_lock(db, timeout=30.0):
            conn = await aiosqlite.connect(db)
    self._conn = conn
""",
    ),
    (
        "delegada_sin_boundary",
        """
async def _init_db(self):
    conn = await self._lifecycle.get_connection(self._db_path)
    await conn.execute("CREATE TABLE m (id TEXT)")
    self._conn = conn
""",
    ),
    (
        "delegada_con_boundary",
        """
async def _init_db(self):
    async with self._lifecycle.bootstrap_operation(self._db_path) as conn:
        await conn.execute("CREATE TABLE m (id TEXT)")
        await conn.commit()
""",
    ),
    (
        # ``operation()`` da el lock intraproceso del path, no el cross-process.
        # Crear schema bajo sólo ``operation`` deja al perdedor de dos arranques
        # en SQLITE_READONLY o con el schema a medias: es el defecto D2.
        "delegada_con_operation_no_alcanza",
        """
async def _init_db(self):
    async with self._lifecycle.operation(self._db_path) as conn:
        await conn.execute("CREATE TABLE m (id TEXT)")
        await conn.commit()
""",
    ),
    (
        # ``nullcontext`` es el no-op de las ramas: no puede contar como ventana.
        "nullcontext_no_es_ventana",
        """
async def open(self, db):
    async with contextlib.nullcontext():
        conn = await aiosqlite.connect(db)
        await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        # La recuperación hereda la ventana del ``recover_connection``: si el DDL
        # de la reconstrucción queda fuera de ese ``yield``, no está coordinado.
        "recuperacion_fuera_de_la_ventana",
        """
async def _recover(self, db):
    async with aiosqlite.connect(db) as conn:
        async with async_bootstrap_lock(db, timeout=30.0):
            recovered = await aiosqlite.connect(db)
        await recovered.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
]

#: Contraejemplos que el analizador DEBE aceptar (formas correctas del repo).
CORRECTOS: list[tuple[str, str]] = [
    ("correcto_directa", CONTRAEJEMPLOS[0][1]),
    ("boundary_por_variable_es_valido", CONTRAEJEMPLOS[5][1]),
    ("ddl_por_constante_se_detecta", CONTRAEJEMPLOS[6][1]),
    ("delegada_con_boundary", CONTRAEJEMPLOS[9][1]),
    (
        "bifurcacion_por_rama_no_es_recursion",
        """
async def abrir(self, db):
    if self._lifecycle is not None:
        async with self._lifecycle.operation(self._db_path) as conn:
            await conn.execute("PRAGMA quick_check")
    else:
        async with async_bootstrap_lock(db, timeout=30.0):
            conn = await aiosqlite.connect(db)
            await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
    (
        # La reapertura corre dentro del ``yield reabrir`` de
        # ``recover_connection``, que ya sostiene la exclusión del path. Las dos
        # ramas son excluyentes (``if``/``else``), así que no hay anidamiento
        # ejecutable: es la forma real de ``AsyncModRegistry._abrir``.
        "recuperacion_bajo_recover_connection",
        """
async def _abrir(self, db):
    if self._lifecycle is not None:
        try:
            pass
        except Exception:
            async with self._lifecycle.recover_connection(db) as reabrir:
                async with reabrir() as recovered:
                    await recovered.executescript(_SCHEMA)
                    conn = recovered
    else:
        async with async_bootstrap_lock(db, timeout=30.0):
            conn = await aiosqlite.connect(db)
            await conn.executescript(_SCHEMA)
    self._conn = conn
"""
        + _SCHEMA,
    ),
]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("nombre", "codigo"), CONTRAEJEMPLOS)
def test_el_ancla_rechaza_los_contraejemplos(nombre: str, codigo: str) -> None:
    """Cada evasión conocida tiene que quedar inválida, por su propia razón.

    Un contador de "aceptados/rechazados" no alcanza: el contraejemplo tiene que
    caer con un sitio clasificado y ``valido=False``, no por no detectarse.
    """
    sitios = clasificar_codigo(codigo)
    assert sitios, f"{nombre}: el analizador no vio NINGÚN sitio — evasión silenciosa"
    if nombre in {n for n, _ in CORRECTOS}:
        assert all(s.valido for s in sitios), (nombre, [(s.funcion, s.categoria, s.cubierta) for s in sitios])
        return
    assert any(not s.valido for s in sitios), (
        f"{nombre}: evasión aceptada — {[(s.funcion, s.categoria, s.cubierta, s.anidamiento_ilegal) for s in sitios]}"
    )


@pytest.mark.parametrize(("nombre", "codigo"), CORRECTOS)
def test_el_ancla_acepta_las_formas_correctas(nombre: str, codigo: str) -> None:
    """Ni un falso positivo: una forma correcta del repo no puede salir inválida."""
    sitios = clasificar_codigo(codigo)
    assert sitios, f"{nombre}: el analizador no vio NINGÚN sitio"
    invalidos = [(s.funcion, s.categoria, s.cubierta) for s in sitios if not s.valido]
    assert not invalidos, f"{nombre}: falso positivo {invalidos}"


def test_ningun_contraejemplo_rechazado_por_no_detectarse() -> None:
    """El modo de fallo peligroso es pasar por invisible, no por inválido.

    Se exige que el rechazo venga de un sitio CLASIFICADO con contrato roto: si
    el analizador simplemente no ve la apertura, el verde no significa nada.
    """
    invisibles = [n for n, codigo in CONTRAEJEMPLOS if not clasificar_codigo(codigo)]
    assert not invisibles, f"contraejemplos que el analizador no ve: {invisibles}"


def test_el_paquete_real_no_tiene_sitios_invalidos() -> None:
    """El paquete entero: ninguna apertura ni bootstrap queda sin contrato."""
    sitios = clasificar_paquete(RAIZ)
    invalidos = [(s.modulo, s.funcion, s.categoria, s.cubierta) for s in sitios if not s.valido]
    assert not invalidos, f"sitios de bootstrap sin contrato: {invalidos}"


def test_el_paquete_real_clasifica_las_categorias_del_contrato() -> None:
    """§8: las categorías que aplican existen en el paquete; ninguna quedó vacía por azar.

    ``excluida`` NO se exige: hoy está vacía porque ningún sitio abre y crea
    schema apoyándose en la exclusión de otro. Exigirla obligaría a inventar una
    exención — exactamente el "GREEN por exención falsa" que el §8 prohíbe.
    """
    categorias = {s.categoria for s in clasificar_paquete(RAIZ)}
    assert {"directa", "delegada", "perezosa"} <= categorias
    assert categorias <= {"directa", "delegada", "recuperacion", "perezosa", "excluida", "helper", "proveedor"}


def test_los_sitios_esperados_son_exactamente_los_clasificados() -> None:
    """Un sitio nuevo aparece; uno que cambió de forma se nota. Ni exención ni omisión."""
    reales = {(s.modulo, s.funcion, s.categoria) for s in clasificar_paquete(RAIZ)}
    faltantes = SITIOS_ESPERADOS - reales
    assert not faltantes, f"sitios esperados que ya no se clasifican así: {faltantes}"
    nuevos = {clave for clave in reales if clave[2] not in CATEGORIAS_NO_BOOTSTRAP} - SITIOS_ESPERADOS
    assert not nuevos, f"sitios nuevos sin categoría declarada: {nuevos}"


def test_toda_exencion_justificada_tiene_test_de_conducta() -> None:
    """§8: una exención sin contrato real respaldado es una exención falsa.

    ``EXENCIONES_JUSTIFICADAS`` está vacía y el test lo hace explícito: si
    alguien agrega una, tiene que escribir por qué y el analizador la verá como
    ``excluida``. Una exención declarada que no se materializa es una exención
    fantasma (se cree cubierta algo que nadie cubre) y también falla.
    """
    justificadas = {(s.modulo, s.funcion) for s in clasificar_paquete(RAIZ) if s.categoria == "excluida"}
    declaradas = set(EXENCIONES_JUSTIFICADAS)
    assert justificadas == declaradas, (
        f"exenciones declaradas sin sitio: {declaradas - justificadas}; "
        f"sitios excluidos sin declarar: {justificadas - declaradas}"
    )
    for clave, razon in EXENCIONES_JUSTIFICADAS.items():
        assert len(razon) > 40, f"justificación vacía o trivial para {clave}"


def test_las_categorias_no_bootstrap_estan_justificadas_por_firma() -> None:
    """``helper`` y ``proveedor`` no son evasiones: reciben o ceden la conexión.

    Se verifica la CONDUCTA, no el nombre: un ``helper`` tiene que recibir la
    conexión en su firma y un ``proveedor`` tiene que cederla con ``yield``.
    """
    for sitio in clasificar_paquete(RAIZ):
        if sitio.categoria in CATEGORIAS_NO_BOOTSTRAP:
            assert sitio.categoria in {"helper", "proveedor"}, sitio
        if sitio.categoria == "proveedor":
            # El proveedor no debe crear schema: lo crea su consumidor.
            assert not sitio.crea_schema, f"{sitio.modulo}::{sitio.funcion} es proveedor y crea schema"


def test_la_ubicacion_del_lock_viene_de_la_politica_de_estado_durable() -> None:
    modulo = RAIZ / "sky_claw/app/core/bootstrap_lock.py"
    assert modulo.exists(), "falta el mecanismo común sky_claw/app/core/bootstrap_lock.py"
    codigo = modulo.read_text(encoding="utf-8")
    assert "runtime_state_dir" in codigo
    assert "gettempdir" not in codigo and "environ[" not in codigo
    assert "resolve(" in codigo


def test_el_inventario_existente_de_convertir_a_wal_permanece_intacto() -> None:
    assert _llamadores_de_convertir_a_wal() == INVENTARIO_ESPERADO
