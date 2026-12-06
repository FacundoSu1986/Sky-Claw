"""REV-02 / Paquete D R2 — §7: ancla de las evasiones DEMOSTRADAS.

El mandato acota el alcance: *"Corregir sólo las evasiones demostradas, sin
reescritura general"*, y enumera cinco controles negativos a añadir:

  1. un proveedor de conexión que abra y ejecute WAL sin coordinación;
  2. DDL bajo ``transaction()`` sin bootstrap cross-process;
  3. recovery que libera el bootstrap antes del DDL;
  4. una salida fallida que abandona una conexión;
  5. el helper de schema llamado fuera de la exclusión.

Y exige distinguir *"lo que el AST puede certificar de lo que necesita pruebas
dinámicas"*. Esta distinción es el eje del archivo:

  * El AST certifica **inventarios y presencia**: qué funciones llaman a qué,
    cuántos portadores de una exclusión hay, si un nombre prohibido aparece.
  * El AST NO puede certificar **orden de ejecución ni cobertura efectiva**:
    un ``async with`` puede estar presente y no envolver nada relevante, o
    envolver código que nunca corre. Eso lo certifican los tests dinámicos
    (F01-*, F02-*, F03-*, F04-*, F05-*).

Cada clase lo declara en su docstring, y cada test dice cuál de los dos es.
No se añade ninguna aserción "por si acaso": sólo las que corresponden a una
evasión que este paquete efectivamente demostró.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

RAIZ = pathlib.Path(__file__).resolve().parent.parent
SKY = RAIZ / "sky_claw"


def _arbol(relativo: str) -> ast.Module:
    return ast.parse((RAIZ / relativo).read_text(encoding="utf-8"))


def _llamadas_en(arbol: ast.AST, nombre: str) -> list[str]:
    """Funciones (o métodos) del módulo que llaman a ``nombre`` como Name."""
    portadores: list[str] = []
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(nodo):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == nombre:
                portadores.append(nodo.name)
    return portadores


def _llamadas_metodo(arbol: ast.AST, nombre: str) -> list[str]:
    """Funciones que llaman a ``algo.nombre(...)`` (Attribute, no Name)."""
    portadores: list[str] = []
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(nodo):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) and sub.func.attr == nombre:
                portadores.append(nodo.name)
    return portadores


def _portadores_de_with(arbol: ast.AST, nombre: str) -> list[str]:
    """Funciones que usan ``nombre`` como gestor en ``with``/``async with``.

    ``async_bootstrap_lock`` se invoca como ``async with async_bootstrap_lock(...)``
    —es un ``AsyncGenerator`` decorado con ``@asynccontextmanager``—, así que no
    aparece como ``ast.Call`` en el cuerpo: aparece dentro de un ``withitem``.
    Buscar sólo ``Call`` devolvía ``[]`` y habría hecho fallar el ancla por la
    razón equivocada (o peor, habría pasado si la lista esperada fuera vacía).
    """
    portadores: list[str] = []
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(nodo):
            if not isinstance(sub, (ast.With, ast.AsyncWith)):
                continue
            for item in sub.items:
                expr = item.context_expr
                hallado = None
                if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
                    hallado = expr.func.id
                elif isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
                    hallado = expr.func.attr
                elif isinstance(expr, ast.Name):
                    hallado = expr.id
                if hallado == nombre:
                    portadores.append(nodo.name)
    return portadores


def _literales_sql(arbol: ast.AST) -> list[str]:
    """Literales de string que parecen SQL, EXCLUYENDO docstrings.

    El texto que explica un contrato no puede gobernar una aserción: hay
    docstrings que nombran ``CREATE TABLE`` justamente para prohibirlo.
    """
    docstrings: set[int] = set()
    for nodo in ast.walk(arbol):
        cuerpo = getattr(nodo, "body", None)
        if not isinstance(cuerpo, list) or not cuerpo:
            continue
        primero = cuerpo[0]
        if (
            isinstance(primero, ast.Expr)
            and isinstance(primero.value, ast.Constant)
            and isinstance(primero.value.value, str)
        ):
            docstrings.add(id(primero.value))
    return [
        nodo.value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Constant)
        and isinstance(nodo.value, str)
        and id(nodo) not in docstrings
        and ("SELECT" in nodo.value.upper() or "CREATE" in nodo.value.upper() or "PRAGMA" in nodo.value.upper())
    ]


# ===========================================================================
# ESTÁTICO (AST) — inventarios y presencia
# ===========================================================================
# Estos tests NO afirman nada sobre ejecución. Afirman que la FORMA del código
# impide volver a introducir una evasión sin que alguien lo note al editar.


def test_ancla_1_ningun_proveedor_nuevo_abre_aiosqlite_fuera_del_boundary() -> None:
    """ESTÁTICO. Evasión 1: proveedor de conexión que abre sin coordinación.

    El inventario completo de módulos que hacen ``aiosqlite.connect`` está
    congelado abajo. El test falla si aparece uno NUEVO o si desaparece uno
    conocido sin actualizar la lista — las dos direcciones importan: un alta es
    la evasión del §7.1 reapareciendo, y una baja sin actualizar la línea base
    deja el ancla certificando un inventario que ya no existe.

    POR QUÉ LA LÍNEA BASE Y NO UNA LISTA CORTA DE "DUEÑOS LEGÍTIMOS"
    -----------------------------------------------------------------
    Cinco módulos hacen ``aiosqlite.connect`` fuera de cualquier boundary de
    bootstrap (``context_manager``, ``router``, ``async_registry``, ``locks``,
    ``registry``). Son PREEXISTENTES: no los introduce D R2, y el mandato
    prohíbe expresamente la reescritura general (*"Corregir sólo las evasiones
    demostradas, sin reescritura general"*). Convertir este ancla en un
    "deberían ser cero" la haría fallar por deuda histórica y obligaría a
    tocar módulos fuera del Write-Set aprobado — es decir, convertiría un
    ancla honesta en una excusa para exceder el mandato.

    Se congelan, se declaran como deuda, y el ancla impide que crezcan. La
    cobertura efectiva de ``async_registry`` (que sí está en el alcance de
    Paquete D) la mide su suite dinámica, no este archivo.

    Lo que esto certifica: que NO hay un ``aiosqlite.connect`` nuevo producto
    de D R2.
    Lo que NO certifica: que los declarados estén cubiertos — eso lo miden
    F03-1/F03-2 (DLQ), F05 (vault) y F04-2 (recovery) en ejecución.
    """
    # Línea base congelada al cierre de D R2. Cualquier cambio exige actualizar
    # esta lista A MANO y justificarlo en el commit.
    inventario_congelado = {
        "sky_claw/app/agent/context_manager.py",
        "sky_claw/app/agent/router.py",
        "sky_claw/app/core/db_lifecycle.py",
        "sky_claw/app/core/dlq_manager.py",
        "sky_claw/app/db/async_registry.py",
        "sky_claw/app/db/journal.py",
        "sky_claw/app/db/locks.py",
        "sky_claw/app/db/registry.py",
        "sky_claw/app/security/credential_vault.py",
    }

    actuales: set[str] = set()
    for archivo in SKY.rglob("*.py"):
        fuente = archivo.read_text(encoding="utf-8")
        if "aiosqlite.connect(" not in fuente:
            continue
        actuales.add(archivo.relative_to(RAIZ).as_posix())

    nuevos = sorted(actuales - inventario_congelado)
    assert not nuevos, (
        f"módulos NUEVOS que abren aiosqlite.connect: {nuevos}. Es la evasión §7.1 (proveedor "
        "que abre y ejecuta WAL sin coordinación). Si el dueño es legítimo, agregalo a la línea "
        "base Y demostrá en un test dinámico que su abre-WAL corre bajo exclusión."
    )
    desaparecidos = sorted(inventario_congelado - actuales)
    assert not desaparecidos, (
        f"la línea base nombra módulos que ya no abren aiosqlite.connect: {desaparecidos}. "
        "Actualizá la lista: un ancla sobre un inventario inexistente no certifica nada."
    )


def test_ancla_2_el_helper_de_schema_tiene_un_unico_dueno_por_emisor() -> None:
    """ESTÁTICO. Evasión 5: el helper de schema llamado fuera de la exclusión.

    Los dos helpers de schema que D R2 tocó tienen que conservar su dueño único.
    Un segundo llamador es exactamente el defecto dominante del repo
    (*arreglar un hermano y no al otro*), reaparecido una quinta vez.

    Certifica el inventario. NO certifica que el llamador esté dentro de la
    exclusión — eso lo mide F03-1 (orden de eventos) y F05-2 (espía SQL).
    """
    vault = _arbol("sky_claw/app/security/credential_vault.py")
    assert _llamadas_en(vault, "_asegurar_schema_vault") == ["_create_connection"], (
        "_asegurar_schema_vault volvió a tener más de un emisor: la creación tiene dueño único "
        "(_create_connection, dentro de la exclusión)"
    )

    dlq = _arbol("sky_claw/app/core/dlq_manager.py")
    # ``_write_transaction`` es la transacción de OPERACIÓN NORMAL: la usan
    # enqueue, _recover_stale_rows, _process_row, _mark_dead... Pedir "un único
    # portador" era una premisa falsa; el contrato de F03 es otro: el DDL de
    # BOOTSTRAP corre dentro de ``async_bootstrap_lock`` y la transacción normal
    # NO lo toma. Eso es lo que se congela acá.
    portadores_exclusion = _portadores_de_with(dlq, "async_bootstrap_lock")
    assert portadores_exclusion == ["_ensure_schema"], (
        "la exclusión de bootstrap del DLQ se toma desde "
        f"{portadores_exclusion}: se esperaba un único portador (_ensure_schema). Un segundo "
        "portador es la evasión §7.5 reapareciendo. Si el nuevo portador es legítimo, "
        "demostralo en un test dinámico que no anide sobre el mismo path."
    )
    # Y el DDL de bootstrap NO puede vivir en un portador que no sea ése.
    portadores_ddl = [nombre for nombre in _llamadas_metodo(dlq, "execute") if nombre == "_create_table"]
    assert not portadores_ddl, f"hay DDL de creación fuera del camino esperado: {portadores_ddl}"


def test_ancla_3_la_verificacion_del_vault_no_crea() -> None:
    """ESTÁTICO. Evasión 5, variante "verificar creando".

    ``_verificar_schema_vault`` no puede contener DDL. Se buscan sentencias
    REALES (literales que no son docstrings) porque el docstring del helper
    nombra ``CREATE TABLE`` para prohibirlo.
    """
    arbol = _arbol("sky_claw/app/security/credential_vault.py")
    objetivo = None
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.AsyncFunctionDef) and nodo.name == "_verificar_schema_vault":
            objetivo = nodo
            break
    assert objetivo is not None, "desapareció _verificar_schema_vault"

    sentencias = _literales_sql(objetivo)
    assert any("sqlite_master" in s for s in sentencias), (
        "la verificación no consulta el catálogo del motor: no distingue 'ya estaba' de 'lo creé'"
    )
    prohibidas = [s for s in sentencias if "CREATE" in s.upper()]
    assert not prohibidas, f"la verificación contiene DDL: {prohibidas}"


def test_ancla_4_la_verificacion_se_llama_desde_initialize() -> None:
    """ESTÁTICO. ``initialize()`` verifica, y el llamador es único.

    Cierra el círculo del test anterior: un helper de sólo lectura que nadie
    llama no protege nada.
    """
    arbol = _arbol("sky_claw/app/security/credential_vault.py")
    assert _llamadas_en(arbol, "_verificar_schema_vault") == ["initialize"], (
        "_verificar_schema_vault no se llama exactamente desde initialize(): "
        f"{_llamadas_en(arbol, '_verificar_schema_vault')}"
    )


def test_ancla_5_toda_apertura_de_recovery_pasa_por_init_single() -> None:
    """ESTÁTICO. Evasión 3: recovery que reabre sin pasar por la exclusión.

    La reapertura de recovery NO puede tener su propio camino de apertura: si
    lo tuviera, el DDL de reconstrucción podría quedar fuera del bootstrap.
    Debe delegar en ``_resolve_connection`` → ``_init_single``.

    Certifica la DELEGACIÓN (forma). Que la delegación efectivamente corra bajo
    la exclusión lo mide F04-1 por posición SQL y F04-2 por orden de eventos.
    """
    arbol = _arbol("sky_claw/app/core/db_lifecycle.py")
    # ``self._resolve_connection(...)`` es Attribute: se busca como método.
    delegantes = _llamadas_metodo(arbol, "_resolve_connection")
    assert delegantes.count("_operation_under_recovery") == 1, (
        "_operation_under_recovery dejó de delegar la apertura en _resolve_connection: si abre "
        f"por su cuenta, la reconstrucción pierde la exclusión de _init_single. "
        f"Portadores: {delegantes}"
    )
    # Y los únicos que abren conexiones son los dos aperturadores legítimos:
    # ``_init_single`` (camino normal, bajo exclusión) y ``_recover_orphaned_wal``
    # (recuperación de WAL huérfano, llamada DESDE ``_init_single`` con la
    # exclusión ya tomada — su cobertura la mide F04-2 por orden de eventos).
    abridores = [
        nombre for nombre in _llamadas_metodo(arbol, "connect") if "aiosqlite.connect(" in _fuente_de(arbol, nombre)
    ]
    assert sorted(abridores) == ["_init_single", "_recover_orphaned_wal"], (
        f"abren conexiones en db_lifecycle: {abridores}. Un tercero sería un camino de apertura "
        "paralelo al boundary y podría dejar la reconstrucción fuera de la exclusión. Si es "
        "legítimo, demostrá con la traza SQL que corre DENTRO del bootstrap."
    )


def _fuente_de(arbol: ast.Module, nombre: str) -> str:
    for nodo in ast.walk(arbol):
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)) and nodo.name == nombre:
            return ast.unparse(nodo)
    return ""


# ===========================================================================
# DECLARACIÓN DE LÍMITES
# ===========================================================================


def test_ancla_6_declaracion_de_limites_del_ast() -> None:
    """Meta-ancla: deja escrito qué NO certifica este archivo.

    El mandato pide distinguir lo certificable por AST de lo que exige prueba
    dinámica. Este test no verifica código: verifica que la distinción esté
    documentada y que existan los tests dinámicos que la cubren. Si alguien
    borra los dinámicos, esto falla y evita que el ancla quede afirmando más
    de lo que puede.
    """
    dinamicos = {
        "F01 (conexión abandonada)": "tests/test_rev02_package_d_r2_f01.py",
        "F02 (garantías transaccionales)": "tests/test_rev02_package_d_r2_f02.py",
        "F02-Journal": "tests/test_rev02_package_d_r2_f02_journal.py",
        "F03 (DLQ standalone)": "tests/test_rev02_package_d_r2_f03.py",
        "F04 (recovery)": "tests/test_rev02_package_d_r2_f04.py",
        "F05 (credential vault)": "tests/test_rev02_package_d_r2_f05.py",
    }
    faltantes = [f"{nombre}: {ruta}" for nombre, ruta in dinamicos.items() if not (RAIZ / ruta).exists()]
    assert not faltantes, (
        "este ancla sólo certifica FORMA; la cobertura efectiva la certifican los tests "
        f"dinámicos y faltan: {faltantes}"
    )

    # Y que el archivo lo diga: la distinción tiene que estar escrita.
    texto = pathlib.Path(__file__).read_text(encoding="utf-8")
    assert "ESTÁTICO" in texto and "dinámic" in texto, (
        "el archivo perdió la distinción estático/dinámico que es su razón de ser"
    )


# ===========================================================================
# F05 (D R3) — INVENTARIO DE APERTURAS POR PUNTO Y FUNCIÓN
# ===========================================================================
#
# POR QUÉ NO ALCANZA EL ANCLA VIGENTE
# ----------------------------------
# ``tests/test_db_connection_invariant.py`` congela el CONTEO POR MÓDULO
# (``CONEXIONES_ESPERADAS``). Eso detecta una apertura ADICIONAL, pero no un
# MOVIMIENTO: si alguien borra el ``connect`` de la función A y lo agrega en la
# función B del MISMO módulo, el conteo del módulo no cambia y el ancla pasa.
#
# El mandato lo dice así: *"La comprobación del conjunto de módulos que contienen
# el texto `aiosqlite.connect(` no basta para detectar nuevas aperturas dentro de
# módulos conocidos."* Este bloque cierra exactamente ese hueco, y sólo ese: no
# re-censan las aperturas de transacción (eso es
# ``test_db_transaction_openers_invariant.py``) ni reemplaza al ancla por módulo
# (que sigue vigente y sigue gobernando).
#
# La unidad del inventario es el PUNTO: (módulo, símbolo contenedor). Un símbolo
# es ``Clase.metodo`` o ``funcion``; ``<modulo>`` es el nivel de módulo. Así, una
# apertura nueva en una función nueva rompe el ancla, y un movimiento entre
# funciones del mismo módulo también.

#: Inventario MEDIDO (no supuesto) sobre ``sky_claw/**.py``. Congelado por
#: igualdad literal: cualquier alta, baja o cambio de multiplicidad rompe.
PUNTOS_DE_APERTURA_ESPERADOS: dict[tuple[str, str], int] = {
    # --- dueño canónico del contrato M-01 ---
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._init_single"): 1,
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._recover_orphaned_wal"): 1,
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._sync_shutdown"): 1,
    # --- fallbacks pre-M-01 con DI opcional ``lifecycle=`` ---
    ("sky_claw/app/agent/router.py", "LLMRouter.open"): 1,
    ("sky_claw/app/core/dlq_manager.py", "DLQManager._connect"): 1,
    ("sky_claw/app/db/async_registry.py", "AsyncModRegistry._abrir"): 2,
    ("sky_claw/app/db/journal.py", "OperationJournal.open"): 1,
    ("sky_claw/app/db/locks.py", "DistributedLockManager.initialize"): 1,
    # --- exenciones deliberadas (triage M-01.1) ---
    # pool propio acotado sobre un archivo con ACL owner-only.
    ("sky_claw/app/security/credential_vault.py", "_SQLitePool._create_connection"): 1,
    # lecturas read-only por operación (en WAL los lectores no bloquean).
    ("sky_claw/app/agent/context_manager.py", "ContextManager._get_mod_metadata"): 1,
    # D-01: lectura de bases LEGADAS ajenas con `mode=ro`/`immutable=1`, y
    # destino del backup con la API de backup de SQLite.
    ("sky_claw/app/core/legacy_state.py", "_abrir_solo_lectura"): 1,
    ("sky_claw/app/core/legacy_state.py", "_backup_consistente"): 1,
    # --- deuda histórica ---
    # legacy sin usos en producción; no se migra sin una razón nueva.
    ("sky_claw/app/db/registry.py", "ModRegistry.open"): 1,
}

#: Clasificación EXHAUSTIVA de cada punto. El ancla exige que no haya puntos sin
#: clasificar ni clasificaciones huérfanas: "deuda histórica" es una decisión
#: declarada, no un cajón para lo que nadie miró.
CLASIFICACION_DE_APERTURAS: dict[tuple[str, str], str] = {
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._init_single"): "canonico",
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._recover_orphaned_wal"): "canonico",
    ("sky_claw/app/core/db_lifecycle.py", "DatabaseLifecycleManager._sync_shutdown"): "canonico",
    ("sky_claw/app/agent/router.py", "LLMRouter.open"): "fallback_pre_m01",
    ("sky_claw/app/core/dlq_manager.py", "DLQManager._connect"): "fallback_pre_m01",
    ("sky_claw/app/db/async_registry.py", "AsyncModRegistry._abrir"): "fallback_pre_m01",
    ("sky_claw/app/db/journal.py", "OperationJournal.open"): "fallback_pre_m01",
    ("sky_claw/app/db/locks.py", "DistributedLockManager.initialize"): "fallback_pre_m01",
    ("sky_claw/app/security/credential_vault.py", "_SQLitePool._create_connection"): "exencion_deliberada",
    ("sky_claw/app/agent/context_manager.py", "ContextManager._get_mod_metadata"): "exencion_deliberada",
    ("sky_claw/app/core/legacy_state.py", "_abrir_solo_lectura"): "exencion_deliberada",
    ("sky_claw/app/core/legacy_state.py", "_backup_consistente"): "exencion_deliberada",
    ("sky_claw/app/db/registry.py", "ModRegistry.open"): "deuda_historica",
}

CATEGORIAS_VALIDAS = {"canonico", "fallback_pre_m01", "exencion_deliberada", "deuda_historica"}


def _inventario_por_punto(arbol: ast.AST) -> dict[str, int]:
    """Cuenta llamadas al conector por símbolo contenedor.

    Reutiliza la resolución de alias del ancla por módulo
    (``tests.test_db_connection_invariant``) en vez de reimplementarla: si esa
    resolución se rompe, se rompen las dos anclas a la vez, que es lo que se
    quiere. Lo que se agrega acá es la DIMENSIÓN que faltaba — el símbolo.
    """
    from tests.test_db_connection_invariant import (
        _es_llamada_a_conector,
        _nombres_conectores,
    )

    alias, directos = _nombres_conectores(arbol)
    encontrados: dict[str, int] = {}

    def visitar(nodo: ast.AST, pila: list[str]) -> None:
        for hijo in ast.iter_child_nodes(nodo):
            if isinstance(hijo, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visitar(hijo, [*pila, hijo.name])
            else:
                if isinstance(hijo, ast.Call) and _es_llamada_a_conector(hijo.func, alias, directos):
                    simbolo = ".".join(pila) if pila else "<modulo>"
                    encontrados[simbolo] = encontrados.get(simbolo, 0) + 1
                visitar(hijo, pila)

    visitar(arbol, [])
    return encontrados


def _inventario_del_paquete() -> dict[tuple[str, str], int]:
    """Inventario real del paquete, medido por AST."""
    resultado: dict[tuple[str, str], int] = {}
    for archivo in sorted(SKY.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"), filename=str(archivo))
        rel = archivo.relative_to(RAIZ).as_posix()
        for simbolo, cantidad in _inventario_por_punto(arbol).items():
            resultado[(rel, simbolo)] = cantidad
    return resultado


def test_f05_1_inventario_por_punto_y_funcion_esta_congelado() -> None:
    """Cada apertura, en su función. Alta, baja, movimiento o multiplicidad rompen.

    Éste es el control que el mandato pide reforzar: el inventario por módulo no
    distingue un movimiento entre funciones del mismo archivo.
    """
    medido = _inventario_del_paquete()
    assert medido == PUNTOS_DE_APERTURA_ESPERADOS, (
        "el inventario de aperturas por punto cambió.\n"
        f"  nuevos   : {sorted(set(medido) - set(PUNTOS_DE_APERTURA_ESPERADOS))}\n"
        f"  faltantes: {sorted(set(PUNTOS_DE_APERTURA_ESPERADOS) - set(medido))}\n"
        f"  con otra multiplicidad: "
        f"{sorted((k, PUNTOS_DE_APERTURA_ESPERADOS[k], medido[k]) for k in set(medido) & set(PUNTOS_DE_APERTURA_ESPERADOS) if medido[k] != PUNTOS_DE_APERTURA_ESPERADOS[k])}"
    )


def test_f05_2_toda_apertura_esta_clasificada_y_ninguna_clasificacion_es_huerfana() -> None:
    """Clasificación exhaustiva: legítima vs deuda histórica, sin cajón vacío."""
    sin_clasificar = sorted(set(PUNTOS_DE_APERTURA_ESPERADOS) - set(CLASIFICACION_DE_APERTURAS))
    assert not sin_clasificar, f"aperturas sin clasificar (no se sabe si son legítimas o deuda): {sin_clasificar}"
    huerfanas = sorted(set(CLASIFICACION_DE_APERTURAS) - set(PUNTOS_DE_APERTURA_ESPERADOS))
    assert not huerfanas, f"clasificaciones que no corresponden a ninguna apertura: {huerfanas}"
    invalidas = {k: v for k, v in CLASIFICACION_DE_APERTURAS.items() if v not in CATEGORIAS_VALIDAS}
    assert not invalidas, f"categorías no reconocidas: {invalidas}"


def test_f05_3_el_detector_resuelve_las_formas_soportadas() -> None:
    """Aliases soportados: módulo, from-import, alias por asignación, submódulo.

    Un ancla que no resuelve ``abrir = aiosqlite.connect`` deja pasar la forma
    natural de esconder una apertura.
    """
    casos = {
        "import aiosqlite\naiosqlite.connect('a.db')\n": 1,
        "import aiosqlite as aio\naio.connect('a.db')\n": 1,
        "from aiosqlite import connect\nconnect('a.db')\n": 1,
        "from aiosqlite import connect as abrir\nabrir('a.db')\n": 1,
        "import aiosqlite.core as c\nc.connect('a.db')\n": 1,
        "import aiosqlite\nabrir = aiosqlite.connect\nabrir('a.db')\n": 1,
        "import sqlite3\nsqlite3.connect('a.db')\n": 1,
        # No-casos: una mención no es una llamada.
        "import aiosqlite\n# aiosqlite.connect('a.db')\n": 0,
        'DOC = "aiosqlite.connect(x)"\n': 0,
        "import aiosqlite\nf = aiosqlite.connect\n": 0,
    }
    for fuente, esperado in casos.items():
        obtenido = sum(_inventario_por_punto(ast.parse(fuente)).values())
        assert obtenido == esperado, f"{fuente!r}: se contó {obtenido}, se esperaba {esperado}"


def test_f05_4_control_negativo_apertura_adicional_en_funcion_nueva(tmp_path: pathlib.Path) -> None:
    """Control negativo sobre COPIA DESCARTABLE: apertura nueva ⇒ se detecta.

    La copia es un archivo temporal con el fuente real; el árbol del repo no se
    toca. Se agrega una función nueva que abre, y el inventario debe verla.
    """
    origen = RAIZ / "sky_claw/app/db/locks.py"
    fuente = origen.read_text(encoding="utf-8")
    base = _inventario_por_punto(ast.parse(fuente))

    ampliada = fuente + (
        "\n\nasync def _apertura_colada():\n    import aiosqlite\n    return await aiosqlite.connect('colada.db')\n"
    )
    copia = tmp_path / "locks_con_apertura_colada.py"
    copia.write_text(ampliada, encoding="utf-8")

    detectado = _inventario_por_punto(ast.parse(copia.read_text(encoding="utf-8")))
    assert "_apertura_colada" in detectado, f"no se detectó la apertura nueva en una función nueva: {sorted(detectado)}"
    assert detectado != base, "el inventario no cambió pese a la apertura colada"


def test_f05_5_control_negativo_movimiento_entre_funciones_del_mismo_modulo(
    tmp_path: pathlib.Path,
) -> None:
    """El caso que el ancla POR MÓDULO no puede ver: MOVER la apertura.

    Se toma un módulo real con UNA apertura, se la quita de su función y se la
    pone en otra función del MISMO archivo. El conteo por módulo queda idéntico
    —el ancla vieja pasaría— y el inventario por punto cambia. Es la demostración
    ejecutable de por qué hacía falta el refuerzo.
    """
    from tests.test_db_connection_invariant import _contar_conexiones_directas

    fuente_original = (RAIZ / "sky_claw/app/db/locks.py").read_text(encoding="utf-8")
    inventario_original = _inventario_por_punto(ast.parse(fuente_original))

    # Mover: se renombra la función que contiene la apertura y se le agrega otra
    # función hermana. El total del módulo NO cambia.
    movida = fuente_original.replace(
        "async def initialize(",
        "async def initialize_movida(",
        1,
    )
    movida += "\n\nasync def initialize():\n    return None\n"

    copia = tmp_path / "locks_movido.py"
    copia.write_text(movida, encoding="utf-8")
    arbol_movido = ast.parse(copia.read_text(encoding="utf-8"))

    total_original = _contar_conexiones_directas(ast.parse(fuente_original))
    total_movido = _contar_conexiones_directas(arbol_movido)
    assert total_movido == total_original, (
        f"el escenario no reproduce el hueco: el conteo por módulo cambió ({total_original} -> {total_movido})"
    )

    inventario_movido = _inventario_por_punto(arbol_movido)
    assert inventario_movido != inventario_original, (
        "el inventario por punto NO detectó el movimiento entre funciones: "
        f"{sorted(inventario_original)} -> {sorted(inventario_movido)}"
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
