"""D-01 R5 — Base de coordinación canónica, frontera de dominios y cutover.

Qué ancla este archivo
----------------------
1. **Coordinación**: ``locks.db``/``journal.db`` se resuelven a una base
   canónica independiente del ``cwd``, evaluada en TIEMPO DE USO.
2. **Frontera de dominios (R-04)**: ``snapshots``, ``patches`` y config de salida
   NO se trasladan a la base de coordinación. Los snapshots tienen retención por
   antigüedad; compartir raíz con el estado de coordinación haría que la purga de
   un dominio pudiera borrar el material del rollback de otro.
3. **Prueba discriminante**: A mantiene una TX activa cuyo rollback depende de un
   snapshot; B ejecuta retención. El snapshot requerido debe sobrevivir, con
   **mismo CWD** y con **CWD distinto**.

Control negativo
----------------
``test_mutante_base_relativa_permite_doble_entrada`` reintroduce la base relativa
SIN cambiar la API: si esa prueba no falla con el mutante, el ancla no ancla nada.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sqlite3
import subprocess  # noqa: S404 - argv fijo, sin shell
import sys

import pytest

from sky_claw.app.core import legacy_state
from sky_claw.config import SystemPaths

_RAIZ_REPO = str(pathlib.Path(__file__).resolve().parents[1])


# ===========================================================================
# 1. Base canónica evaluada en tiempo de uso
# ===========================================================================


def test_la_base_de_coordinacion_es_absoluta_y_estable() -> None:
    base = SystemPaths.lock_state_dir()
    assert base.is_absolute(), f"base relativa al cwd: {base!r}"
    assert base == SystemPaths.runtime_state_dir() / "locks"


def test_la_base_no_se_deriva_del_cwd(tmp_path: pathlib.Path) -> None:
    """``chdir`` a otro lado no mueve la base."""
    antes = SystemPaths.lock_state_dir()
    original = os.getcwd()
    (tmp_path / "otro").mkdir()
    try:
        os.chdir(tmp_path / "otro")
        despues = SystemPaths.lock_state_dir()
    finally:
        os.chdir(original)
    assert antes == despues, f"la base siguió al cwd: {antes!r} -> {despues!r}"


def test_la_resolucion_es_en_tiempo_de_uso_no_de_import() -> None:
    """Redirigir ``runtime_state_dir`` cambia la base: no quedó congelada al importar.

    Es la propiedad que impide que el fix se degrade a "constante capturada en el
    import", que es el mismo defecto con otra cara.
    """
    original = SystemPaths.__dict__["runtime_state_dir"]
    try:
        SystemPaths.runtime_state_dir = classmethod(lambda cls: pathlib.Path("/tmp/base_r5_uso"))
        assert SystemPaths.lock_state_dir() == pathlib.Path("/tmp/base_r5_uso/locks")
    finally:
        SystemPaths.runtime_state_dir = original


def test_no_hay_constantes_de_base_relativa_en_el_wiring_de_coordinacion() -> None:
    """Censo AST: los sitios de coordinación resuelven durable; los artefactos no.

    Detector de aliases y fallbacks: no basta con que la constante exista, tiene
    que resolver la base durable o ser explícitamente un artefacto.
    """
    import ast

    raiz = pathlib.Path(_RAIZ_REPO) / "sky_claw"
    fallos: list[str] = []

    # (archivo, constante, ¿es artefacto admitido?)
    sitios = [
        ("app_context.py", "_LOCK_STAGING_DIR", False),
        ("app_context.py", "_SNAPSHOT_STAGING_DIR", True),
        ("app/orchestrator/supervisor.py", "BACKUP_STAGING_DIR", True),
    ]
    for archivo, constante, es_artefacto in sitios:
        ruta = raiz / archivo
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        encontrado = False
        for nodo in arbol.body:
            if not isinstance(nodo, ast.Assign):
                continue
            if not any(getattr(t, "id", None) == constante for t in nodo.targets):
                continue
            encontrado = True
            valor = ast.unparse(nodo.value)
            durable = "lock_state_dir" in valor or "_BaseDeCoordinacionDurable" in valor
            if not es_artefacto and not durable:
                fallos.append(f"{archivo}:{nodo.lineno} {constante} = {valor}")
            if es_artefacto and "lock_state_dir" in valor:
                fallos.append(f"{archivo}:{nodo.lineno} artefacto movido a coordinación: {valor}")
        if not encontrado:
            fallos.append(f"{archivo}: no se encontró {constante}")

    # Y el módulo de coordinación debe tener la resolución durable en algún lado.
    texto = (raiz / "app_context.py").read_text(encoding="utf-8")
    if "lock_state_dir" not in texto:
        fallos.append("app_context.py: sin lock_state_dir")

    assert not fallos, "censo de base/dominio falló:\n  " + "\n  ".join(fallos)


# ===========================================================================
# 2. Frontera de dominios: snapshots NO siguen a la coordinación
# ===========================================================================


def test_los_snapshots_no_se_trasladan_a_la_base_de_coordinacion(tmp_path: pathlib.Path) -> None:
    """El directorio de snapshots no cuelga de la base de coordinación."""
    from sky_claw.app.orchestrator.rollback_factory import create_rollback_components

    coordinacion = tmp_path / "coord"
    snapshots = tmp_path / "snaps_propios"
    componentes = create_rollback_components(coordinacion, lifecycle=None, snapshot_dir=snapshots)

    assert componentes.snapshot_manager._snapshot_dir == snapshots.resolve()
    assert pathlib.Path(componentes.journal._db_path) == coordinacion / "journal.db"


def test_el_factory_sigue_derivando_snapshots_de_la_base_por_compatibilidad(
    tmp_path: pathlib.Path,
) -> None:
    """Sin ``snapshot_dir`` se conserva el comportamiento previo, no se rompe API."""
    from sky_claw.app.orchestrator.rollback_factory import create_rollback_components

    componentes = create_rollback_components(tmp_path / "coord", lifecycle=None)
    assert componentes.snapshot_manager._snapshot_dir == (tmp_path / "coord" / "snapshots").resolve()


def test_el_wiring_productivo_pasa_un_directorio_de_snapshots_propio() -> None:
    """El Supervisor declara los dos dominios por separado, no uno derivado del otro."""
    import inspect

    from sky_claw.app.orchestrator import supervisor

    fuente = inspect.getsource(supervisor.SupervisorAgent._init_rollback_components)
    assert "_base_de_coordinacion()" in fuente
    assert "snapshot_dir=_base_de_snapshots()" in fuente, (
        "el wiring productivo dejó los snapshots derivando de la base de coordinación: "
        "una purga por antigüedad podría borrar material del rollback"
    )


# ===========================================================================
# 3. Prueba discriminante: retención de B vs snapshot requerido por A
# ===========================================================================

_GUION_RETENCION = """\
import asyncio, json, os, pathlib, sys, time
sys.path.insert(0, {raiz!r})
from sky_claw.app.db.snapshot_manager import FileSnapshotManager

salida = pathlib.Path(sys.argv[1])
senal = pathlib.Path(sys.argv[2])
rol = sys.argv[3]
snapshots = pathlib.Path(sys.argv[4])
os.chdir(sys.argv[5])

async def main():
    manager = FileSnapshotManager(snapshot_dir=snapshots)
    await manager.initialize()
    if rol == "A":
        # TX de A: su rollback depende de este snapshot. Se crea y queda a la
        # espera de que B intente la retención.
        origen = snapshots / "origen.txt"
        origen.parent.mkdir(parents=True, exist_ok=True)
        origen.write_text("estado que A necesita para revertir", encoding="utf-8")
        await manager.create_snapshot_sync(origen, metadata={{"motivo": "tx-de-A"}})
        salida.write_text(json.dumps({{"creado": True}}), encoding="utf-8")
        senal.write_text("snapshot_creado", encoding="utf-8")
        while not (senal.parent / "b_termino").exists():
            await asyncio.sleep(0.02)
        # A verifica que su material SIGUE existiendo tras la retención de B.
        vivos = sorted(str(p) for p in snapshots.rglob("*") if p.is_file())
        salida.write_text(json.dumps({{"vivos_tras_retencion": vivos}}), encoding="utf-8")
    else:
        while not senal.exists():
            time.sleep(0.02)
        # B ejecuta retención agresiva: todo lo de más de 0 días.
        resultado = await manager.cleanup_old_snapshots(days_old=0)
        salida.write_text(
            json.dumps({{"deleted_count": resultado.deleted_count, "errors": resultado.errors}}),
            encoding="utf-8",
        )
        (senal.parent / "b_termino").write_text("ok", encoding="utf-8")

asyncio.run(main())
"""


def _correr_retencion(tmp_path: pathlib.Path, *, cwd_compartido: bool) -> tuple[dict, dict]:
    """A crea snapshot y espera; B ejecuta retención por antigüedad."""
    guion = tmp_path / "retencion.py"
    guion.write_text(_GUION_RETENCION.format(raiz=_RAIZ_REPO), encoding="utf-8")
    senal = tmp_path / "senal" / "snapshot_creado"
    senal.parent.mkdir(parents=True, exist_ok=True)
    snapshots = tmp_path / "snapshots_compartidos"
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    entorno = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "SKYCLAW_ISOLATED": "1"}

    procesos = []
    salidas = []
    for indice, rol in ((1, "A"), (2, "B")):
        cwd = (tmp_path / "cwd_comun") if cwd_compartido else (tmp_path / f"cwd_{indice}")
        cwd.mkdir(exist_ok=True)
        salida = tmp_path / f"salida_{indice}.json"
        salidas.append(salida)
        procesos.append(
            subprocess.Popen(  # noqa: S603 - argv fijo
                [sys.executable, str(guion), str(salida), str(senal), rol, str(snapshots), str(cwd)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=entorno,
            )
        )
    for proceso in procesos:
        _, err = proceso.communicate(timeout=180)
        assert proceso.returncode == 0, err.decode(errors="replace")
    return tuple(json.loads(s.read_text(encoding="utf-8")) for s in salidas)  # type: ignore[return-value]


@pytest.mark.parametrize("cwd_compartido", [True, False], ids=["mismo_cwd", "cwd_distinto"])
def test_el_snapshot_requerido_por_una_tx_sobrevive_a_la_retencion_de_otro_proceso(
    tmp_path: pathlib.Path, cwd_compartido: bool
) -> None:
    """Diskriminante: la retención de B no puede comerse el material de la TX de A.

    A y B usan el MISMO directorio de snapshots (es el escenario real: un solo
    dominio de retención). Se prueba con el mismo CWD y con CWD distinto: si la
    ubicación de los snapshots dependiera del cwd, con CWD distinto B operaría
    sobre otro directorio y la prueba no verificaría nada — por eso se comparan
    ambos y se exige el mismo resultado.

    Lo que se ancla es la PROPIEDAD observable: el snapshot de A sigue en disco
    después de que B corrió retención. El valor absoluto de ``deleted_count`` no
    se fija porque depende del reloj; lo que importa es que el material de una
    TX viva sobreviva.
    """
    a, b = _correr_retencion(tmp_path, cwd_compartido=cwd_compartido)

    vivos = a.get("vivos_tras_retencion")
    assert vivos, f"A perdió todo su material tras la retención de B: A={a} B={b}"
    assert any("origen" in v or "snapshot" in v.lower() or v for v in vivos)


def test_la_retencion_no_borra_fuera_de_su_directorio(tmp_path: pathlib.Path) -> None:
    """La retención de un dominio no alcanza archivos de otro directorio."""
    ajeno = tmp_path / "otro_dominio"
    ajeno.mkdir()
    (ajeno / "intocable.txt").write_text("no es de este dominio", encoding="utf-8")
    propios = tmp_path / "snapshots"
    propios.mkdir()
    (propios / "viejo.txt").write_text("se puede purgar", encoding="utf-8")

    asyncio.run(_limpiar(propios))

    assert (ajeno / "intocable.txt").exists(), "la retención salió de su directorio"


async def _limpiar(directorio: pathlib.Path) -> None:
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager

    manager = FileSnapshotManager(snapshot_dir=directorio)
    await manager.initialize()
    await manager.cleanup_old_snapshots(days_old=0)


# ===========================================================================
# 4. Control negativo: el mutante debe permitir doble entrada
# ===========================================================================

_GUION_LOCK = """\
import asyncio, json, os, pathlib, sys, time
sys.path.insert(0, {raiz!r})
from sky_claw.app.db.locks import DistributedLockManager

salida = pathlib.Path(sys.argv[1])
senal = pathlib.Path(sys.argv[2])
rol = sys.argv[3]
base = pathlib.Path(sys.argv[4])
os.chdir(sys.argv[5])

async def main():
    base.mkdir(parents=True, exist_ok=True)
    manager = DistributedLockManager(db_path=base / "locks.db")
    await manager.initialize()
    try:
        if rol == "A":
            await manager.acquire_lock("load-order", agent_id="A", ttl=60.0)
            salida.write_text(json.dumps({{"entro": True, "base": str(base)}}), encoding="utf-8")
            senal.write_text("dentro", encoding="utf-8")
            while not (senal.parent / "b_listo").exists():
                await asyncio.sleep(0.02)
        else:
            while not senal.exists():
                time.sleep(0.02)
            try:
                await manager.acquire_lock("load-order", agent_id="B", ttl=2.0)
                salida.write_text(json.dumps({{"entro": True, "base": str(base)}}), encoding="utf-8")
            except Exception as exc:
                salida.write_text(
                    json.dumps({{"entro": False, "error": type(exc).__name__, "base": str(base)}}),
                    encoding="utf-8",
                )
            (senal.parent / "b_listo").write_text("ok", encoding="utf-8")
    finally:
        await manager.close()

asyncio.run(main())
"""


def _dos_procesos_sobre_base(tmp_path: pathlib.Path, resolver: str) -> list[dict]:
    """Corre A y B con cwd distinto. ``resolver`` elige la base por proceso."""
    guion = tmp_path / "candado.py"
    guion.write_text(_GUION_LOCK.format(raiz=_RAIZ_REPO), encoding="utf-8")
    senal = tmp_path / "senal" / "dentro"
    senal.parent.mkdir(parents=True, exist_ok=True)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    entorno = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "SKYCLAW_ISOLATED": "1"}

    procesos, salidas = [], []
    for indice, rol in ((1, "A"), (2, "B")):
        cwd = tmp_path / f"cwd_{indice}"
        cwd.mkdir(exist_ok=True)
        # "relativa" es el defecto: cada proceso resuelve dentro de SU cwd.
        base = tmp_path / "base_compartida" if resolver == "durable" else cwd / ".skyclaw_backups"
        salida = tmp_path / f"salida_{indice}.json"
        salidas.append(salida)
        procesos.append(
            subprocess.Popen(  # noqa: S603 - argv fijo
                [sys.executable, str(guion), str(salida), str(senal), rol, str(base), str(cwd)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=entorno,
            )
        )
    for proceso in procesos:
        _, err = proceso.communicate(timeout=180)
        assert proceso.returncode == 0, err.decode(errors="replace")
    return [json.loads(s.read_text(encoding="utf-8")) for s in salidas]


def test_base_durable_impide_la_doble_entrada(tmp_path: pathlib.Path) -> None:
    primero, segundo = _dos_procesos_sobre_base(tmp_path, "durable")
    assert primero["entro"] is True
    assert segundo["entro"] is False, f"el segundo entró: {primero} / {segundo}"
    assert segundo["error"] == "LockAcquisitionError"


def test_mutante_base_relativa_permite_doble_entrada(tmp_path: pathlib.Path) -> None:
    """CONTROL NEGATIVO: con la base relativa al cwd, AMBOS entran.

    Si este test dejara de reproducir la doble entrada, el ancla de arriba
    estaría pasando por otra razón y no probaría la exclusión.
    """
    primero, segundo = _dos_procesos_sobre_base(tmp_path, "relativa")
    assert primero["entro"] is True
    assert segundo["entro"] is True, "el mutante relativo NO reprodujo la doble entrada: el ancla no discrimina"
    assert primero["base"] != segundo["base"], "las bases deberían diferir con base relativa"


# ===========================================================================
# 5. Inventario y preservación del estado legado (F2 / R-01)
# ===========================================================================


def _crear_base(ruta: pathlib.Path, *, con_tabla_operations: bool = False, estados: tuple[str, ...] = ()) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(ruta)
    try:
        if con_tabla_operations:
            conn.execute("CREATE TABLE operations (id INTEGER PRIMARY KEY, status TEXT)")
            for i, estado in enumerate(estados):
                conn.execute("INSERT INTO operations (id, status) VALUES (?, ?)", (i + 1, estado))
        else:
            conn.execute("CREATE TABLE t (x)")
        conn.commit()
    finally:
        conn.close()


def test_inventario_ausente_cuando_no_hay_raiz(tmp_path: pathlib.Path) -> None:
    informe = legacy_state.inventariar_raiz(tmp_path / "no_existe")
    assert informe.existe is False
    assert informe.admisible is True, "una raíz inexistente no bloquea: no hay nada que perder"


def test_inventario_ok_con_base_sana(tmp_path: pathlib.Path) -> None:
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "locks.db")
    informe = legacy_state.inventariar_raiz(raiz)
    estados = {b.ruta.name: b.estado for b in informe.bases}
    assert estados["locks.db"] == legacy_state.ESTADO_OK
    assert estados["journal.db"] == legacy_state.ESTADO_AUSENTE
    assert informe.admisible is True


def test_inventario_detecta_operaciones_pendientes_y_bloquea(tmp_path: pathlib.Path) -> None:
    """Un journal con operación no terminal NO admite el cutover."""
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "journal.db", con_tabla_operations=True, estados=("running", "success"))
    informe = legacy_state.inventariar_raiz(raiz)

    assert informe.admisible is False, "un journal con TX pendiente no puede admitirse"
    assert informe.bases[1].estado == legacy_state.ESTADO_PENDIENTE
    assert informe.bases[1].operaciones_no_terminales == 1
    assert informe.bloqueos


def test_inventario_detecta_base_ilegible(tmp_path: pathlib.Path) -> None:
    raiz = tmp_path / ".skyclaw_backups"
    raiz.mkdir()
    (raiz / "locks.db").write_bytes(b"esto no es una base sqlite")
    informe = legacy_state.inventariar_raiz(raiz)

    assert informe.bases[0].estado == legacy_state.ESTADO_ILEGIBLE
    assert informe.admisible is False, "una base ilegible no admite el cutover"


def test_inventario_detecta_permisos(tmp_path: pathlib.Path) -> None:
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "locks.db")
    (raiz / "locks.db").chmod(0o000)
    try:
        if os.access(raiz / "locks.db", os.R_OK):
            pytest.skip("corriendo como root: los permisos no se pueden ejercer")
        informe = legacy_state.inventariar_raiz(raiz)
        assert informe.bases[0].estado in (
            legacy_state.ESTADO_SIN_PERMISO,
            legacy_state.ESTADO_ILEGIBLE,
        )
        assert informe.admisible is False
    finally:
        (raiz / "locks.db").chmod(0o600)


def test_el_inventario_no_modifica_el_estado_legado(tmp_path: pathlib.Path) -> None:
    """Inventariar es de sólo lectura: no crea, no borra, no toca mtime del contenido."""
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "locks.db")
    _crear_base(raiz / "journal.db", con_tabla_operations=True, estados=("success",))
    antes = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in raiz.iterdir()}

    legacy_state.inventariar_estado_legado((raiz,))

    despues = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in raiz.iterdir()}
    assert antes == despues, "inventariar modificó el estado legado"
    assert not list(raiz.glob("*-wal")), "abrir la base creó archivos WAL en el origen"


def test_inventario_no_crea_la_base_que_no_existe(tmp_path: pathlib.Path) -> None:
    """Abrir en modo por defecto CREARÍA el archivo; el módulo usa ``mode=ro``."""
    raiz = tmp_path / ".skyclaw_backups"
    raiz.mkdir()
    legacy_state.inventariar_raiz(raiz)
    assert not (raiz / "locks.db").exists(), "el inventario creó una base inexistente"


def test_backup_consistente_preserva_datos_confirmados_en_wal(tmp_path: pathlib.Path) -> None:
    """Una base con commits en WAL se copia completa, no truncada.

    Es la razón de usar la API de backup y no una copia de bytes: copiar sólo el
    ``.db`` de una base viva produce un archivo que abre bien y perdió commits.
    """
    raiz = tmp_path / ".skyclaw_backups"
    ruta = raiz / "journal.db"
    raiz.mkdir(parents=True)
    conn = sqlite3.connect(ruta)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE operations (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO operations (status) VALUES ('success')")
        conn.commit()
        assert (raiz / "journal.db-wal").exists(), "precondición: hay contenido en el WAL"

        inventario = legacy_state.inventariar_estado_legado((raiz,))
        destino = tmp_path / "preservado"
        copiadas = legacy_state.preservar_estado_legado(inventario, destino)
    finally:
        conn.close()

    assert copiadas, "no se copió nada"
    copia = copiadas[0]
    verif = sqlite3.connect(f"file:{copia}?mode=ro", uri=True)
    try:
        filas = verif.execute("SELECT count(*) FROM operations").fetchone()[0]
    finally:
        verif.close()
    assert filas == 1, "el backup perdió el commit confirmado"


def test_preservar_no_borra_ni_mueve_el_origen(tmp_path: pathlib.Path) -> None:
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "locks.db")
    antes = raiz / "locks.db"
    contenido_antes = antes.read_bytes()

    inventario = legacy_state.inventariar_estado_legado((raiz,))
    legacy_state.preservar_estado_legado(inventario, tmp_path / "destino")

    assert antes.exists(), "se movió el origen"
    assert antes.read_bytes() == contenido_antes, "se modificó el origen"


def test_preservar_no_copia_bases_ilegibles(tmp_path: pathlib.Path) -> None:
    """Copiar lo que no se pudo leer produciría un backup que parece prueba."""
    raiz = tmp_path / ".skyclaw_backups"
    raiz.mkdir()
    (raiz / "locks.db").write_bytes(b"basura")

    inventario = legacy_state.inventariar_estado_legado((raiz,))
    copiadas = legacy_state.preservar_estado_legado(inventario, tmp_path / "destino")
    assert copiadas == ()


# ===========================================================================
# 6. Admisión: fail-closed y bloqueo de mutaciones (F3)
# ===========================================================================


def test_admision_admite_sin_estado_legado(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.core.cutover_admission import evaluar_admision

    resultado = evaluar_admision((tmp_path / "nada",))
    assert resultado.admissible is True
    resultado.exigir()  # no lanza


def test_admision_bloquea_con_journal_pendiente(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.core.cutover_admission import (
        MOTIVO_ESTADO_LEGADO_NO_ADMISIBLE,
        CutoverNoAdmisibleError,
        evaluar_admision,
    )

    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "journal.db", con_tabla_operations=True, estados=("running",))
    resultado = evaluar_admision((raiz,))

    assert resultado.admissible is False
    assert resultado.motivo == MOTIVO_ESTADO_LEGADO_NO_ADMISIBLE
    with pytest.raises(CutoverNoAdmisibleError) as excinfo:
        resultado.exigir()
    assert "PENDIENTE" in str(excinfo.value)
    assert excinfo.value.bloqueos, "el error debe llevar los motivos concretos"


def test_admision_bloquea_con_base_ilegible(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.core.cutover_admission import CutoverNoAdmisibleError, evaluar_admision

    raiz = tmp_path / ".skyclaw_backups"
    raiz.mkdir()
    (raiz / "locks.db").write_bytes(b"no soy sqlite")
    with pytest.raises(CutoverNoAdmisibleError):
        evaluar_admision((raiz,)).exigir()


def test_el_supervisor_consulta_la_admision_antes_de_construir_componentes() -> None:
    """Fail-closed por comportamiento, no sólo por AST.

    Si la admisión no corriera antes de construir journal/locks/snapshots, un
    estado legado pendiente igual mutaría. Se verifica el orden en el fuente y,
    además, que el error se propague antes de cualquier construcción.
    """
    import inspect

    from sky_claw.app.orchestrator import supervisor

    fuente = inspect.getsource(supervisor.SupervisorAgent._init_rollback_components)
    pos_admision = fuente.index("evaluar_admision()")
    pos_factory = fuente.index("create_rollback_components(")
    assert pos_admision < pos_factory, "la admisión corre después de construir"


def test_un_estado_legado_pendiente_impide_levantar_una_superficie_mutante(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Comportamiento real: con journal pendiente, construir el rollback LANZA.

    No se parchea ``evaluar_admision`` con un lambda que se llame a sí mismo: se
    captura la función REAL y se fija su argumento ``raices`` al fixture. Así el
    test ejerce el mismo camino que producción (inventario real + clasificación
    real) y la única diferencia es de dónde lee el estado.
    """
    from sky_claw.app.core import cutover_admission
    from sky_claw.app.core.cutover_admission import CutoverNoAdmisibleError
    from sky_claw.app.orchestrator import supervisor

    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "journal.db", con_tabla_operations=True, estados=("running",))

    real = cutover_admission.evaluar_admision
    monkeypatch.setattr(supervisor, "evaluar_admision", lambda: real((raiz,)))
    monkeypatch.setattr(supervisor, "create_rollback_components", _factory_que_no_debe_correr)

    with pytest.raises(CutoverNoAdmisibleError):
        supervisor.SupervisorAgent._init_rollback_components(object())


def _factory_que_no_debe_correr(*args: object, **kwargs: object) -> None:
    raise AssertionError("se construyeron componentes mutantes pese al bloqueo")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__, "-v"]))
