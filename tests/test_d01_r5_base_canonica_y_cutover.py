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
import contextlib
import hashlib
import json
import os
import pathlib
import sqlite3
import subprocess  # noqa: S404 - argv fijo, sin shell
import sys
from collections.abc import Iterator

import pytest

from sky_claw.app.core import legacy_state
from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.config import SystemPaths

_RAIZ_REPO = str(pathlib.Path(__file__).resolve().parents[1])


def _terminar_sobrevivientes(procesos: list[subprocess.Popen[bytes]]) -> None:
    """Termina (``kill`` acotado de respaldo) y cosecha todo hijo todavía vivo."""
    for proceso in procesos:
        if proceso.poll() is None:
            proceso.terminate()
            try:
                proceso.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proceso.kill()
                proceso.wait(timeout=10)


@contextlib.contextmanager
def _hijos_cosechados() -> Iterator[list[subprocess.Popen[bytes]]]:
    """Lista de hijos que se termina y cosecha AUNQUE falle el lanzamiento.

    Si preparar o lanzar a B falla, A ya está corriendo: sin este ``finally``
    quedaba vivo esperando una señal que nunca llega.
    """
    procesos: list[subprocess.Popen[bytes]] = []
    try:
        yield procesos
    finally:
        _terminar_sobrevivientes(procesos)


def _esperar_y_cosechar(procesos: list[subprocess.Popen[bytes]], *, plazo: float = 180.0) -> list[bytes]:
    """Espera a TODOS los hijos y, pase lo que pase, no deja ninguno vivo.

    Si B muere antes de escribir su señal, A espera para siempre: un
    ``communicate(timeout=...)`` que lanza no lo termina, y una aserción fallida
    sobre el primero dejaba al segundo corriendo. Acá cada hijo sobreviviente se
    termina (con ``kill`` acotado de respaldo) y se cosecha en el ``finally``.
    """
    errores: list[bytes] = []
    try:
        for proceso in procesos:
            _, err = proceso.communicate(timeout=plazo)
            errores.append(err)
    finally:
        _terminar_sobrevivientes(procesos)
    for proceso, err in zip(procesos, errores, strict=True):
        assert proceso.returncode == 0, err.decode(errors="replace")
    return errores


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
import asyncio, hashlib, json, os, pathlib, sys, time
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
        # R6/REV-03: el ORIGEN se escribe FUERA del directorio de snapshots.
        # En R5 vivía dentro y el ``rglob`` lo encontraba aunque la copia hubiera
        # sido borrada: la prueba no podía fallar. El material cuyo destino es la
        # copia es ``info.snapshot_path``, y es lo único que se reporta.
        fuera = snapshots.parent / "material_de_A"
        fuera.mkdir(parents=True, exist_ok=True)
        origen = fuera / "origen.txt"
        origen.write_text("estado que A necesita para revertir", encoding="utf-8")
        sha_origen = hashlib.sha256(origen.read_bytes()).hexdigest()
        info = await manager.create_snapshot_sync(origen, metadata={{"motivo": "tx-de-A"}})
        salida.write_text(json.dumps({{"creado": True}}), encoding="utf-8")
        senal.write_text("snapshot_creado", encoding="utf-8")
        while not (senal.parent / "b_termino").exists():
            await asyncio.sleep(0.02)
        # A verifica que SU COPIA sigue existiendo tras la retención de B.
        copia = pathlib.Path(info.snapshot_path)
        salida.write_text(
            json.dumps(
                {{
                    "snapshot_path": str(copia),
                    "sobrevivio": copia.is_file(),
                    "checksum_esperado": info.checksum,
                    "sha_origen": sha_origen,
                    "sha_copia": hashlib.sha256(copia.read_bytes()).hexdigest() if copia.is_file() else None,
                }}
            ),
            encoding="utf-8",
        )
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

    salidas = []
    with _hijos_cosechados() as procesos:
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
        _esperar_y_cosechar(procesos)
    return tuple(json.loads(s.read_text(encoding="utf-8")) for s in salidas)  # type: ignore[return-value]


class _SnapshotDeLaTxBorradoError(AssertionError):
    """La retención borró el snapshot de la TX viva: el ÚNICO fallo que el XFAIL documenta."""


@pytest.mark.xfail(
    strict=True,
    # R7: acotado a la causa conocida. Un hijo que no importa, un timeout o un
    # retorno distinto de 0 ya NO se leen como «el defecto documentado».
    raises=_SnapshotDeLaTxBorradoError,
    reason=(
        "D-01 R6 / REV-03 (hallazgo NUEVO): la garantía que este test afirma NO "
        "está implementada. `cleanup_old_snapshots` borra por antigüedad pura y "
        "no consulta ninguna TX abierta, así que con days_old=0 elimina el "
        "snapshot del que depende el rollback de A (deleted_count=2, medido). "
        "En R5 esto pasaba por una aserción tautológica que no podía fallar. "
        "Corregir la retención exige que el gestor de snapshots conozca las TX "
        "abiertas: es un cambio de diseño fuera del alcance de D-01. strict=True "
        "para que nadie lo lea como 'cubierto': si algún día se implementa, este "
        "test pasa a XPASS y obliga a promoverlo."
    ),
)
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

    # R6/REV-03: acá había ``any("origen" in v or "snapshot" in v.lower() or v ...)``,
    # verdadera para CUALQUIER cadena no vacía: no podía fallar. Y el ``rglob``
    # contaba el ORIGEN, que vivía dentro del directorio de snapshots. Ambas
    # fuentes de falso verde están eliminadas: ahora se mira la copia concreta
    # que A obtuvo (``SnapshotInfo.snapshot_path``) y si el archivo está.
    copia = a.get("snapshot_path")
    assert copia, f"A no registró su snapshot: A={a} B={b}"
    sobrevivio = a.get("sobrevivio")
    assert isinstance(sobrevivio, bool), f"resultado inválido de A (no es el defecto documentado): {a}"
    if not sobrevivio:
        raise _SnapshotDeLaTxBorradoError(
            f"la retención de B borró el snapshot que la TX de A necesita: copia={copia} A={a} B={b}"
        )
    assert pathlib.Path(copia).is_file(), f"la copia declarada no existe: {copia}"
    assert a.get("sha_copia") == a.get("sha_origen"), f"la copia sobreviviente no conserva los bytes: {a}"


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
os.chdir(sys.argv[5])
# R7: "@supervisor" y "@agente" resuelven la base con el WIRING PRODUCTIVO de
# cada superficie (GUI vs agente LLM), DESPUÉS del chdir. Una ruta compartida
# inyectada no prueba que las dos superficies elijan la misma autoridad.
if sys.argv[4] == "@supervisor":
    from sky_claw.app.orchestrator.supervisor import _base_de_coordinacion
    base = _base_de_coordinacion()
elif sys.argv[4] == "@agente":
    from sky_claw.app_context import _LOCK_STAGING_DIR
    base = pathlib.Path(os.fspath(_LOCK_STAGING_DIR))
else:
    base = pathlib.Path(sys.argv[4])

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

    salidas = []
    with _hijos_cosechados() as procesos:
        for indice, rol in ((1, "A"), (2, "B")):
            cwd = tmp_path / f"cwd_{indice}"
            cwd.mkdir(exist_ok=True)
            # "relativa" es el defecto: cada proceso resuelve dentro de SU cwd.
            if resolver == "produccion":
                base = "@supervisor" if rol == "A" else "@agente"
            elif resolver == "durable":
                base = tmp_path / "base_compartida"
            else:
                base = cwd / ".skyclaw_backups"
            salida = tmp_path / f"salida_{indice}.json"
            salidas.append(salida)
            procesos.append(
                subprocess.Popen(  # noqa: S603 - argv fijo
                    [sys.executable, str(guion), str(salida), str(senal), rol, str(base), str(cwd)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=entorno,
                    cwd=str(cwd),
                )
            )
        _esperar_y_cosechar(procesos)
    return [json.loads(s.read_text(encoding="utf-8")) for s in salidas]


def test_base_durable_impide_la_doble_entrada(tmp_path: pathlib.Path) -> None:
    primero, segundo = _dos_procesos_sobre_base(tmp_path, "durable")
    assert primero["entro"] is True
    assert segundo["entro"] is False, f"el segundo entró: {primero} / {segundo}"
    assert segundo["error"] == "LockAcquisitionError"


def test_wiring_productivo_gui_y_agente_comparten_autoridad_con_cwd_distinto(tmp_path: pathlib.Path) -> None:
    """GUI (``SupervisorAgent``) y agente LLM (``AppContext``), CWD distinto: una autoridad.

    Los dos procesos resuelven la base con el código PRODUCTIVO de su
    superficie —no con una ruta inyectada— y sólo uno entra al recurso. Es la
    propiedad de D-01 enunciada sobre el mecanismo: el lock cross-process sólo
    excluye si TODOS los mutadores abren la MISMA base física.
    """
    primero, segundo = _dos_procesos_sobre_base(tmp_path, "produccion")
    assert os.path.samefile(primero["base"], segundo["base"]), (primero, segundo)
    assert pathlib.Path(primero["base"]).is_relative_to(tmp_path / "home"), primero
    assert primero["entro"] is True
    assert segundo["entro"] is False, f"el agente entró con la GUI dentro: {primero} / {segundo}"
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


def _crear_base(
    ruta: pathlib.Path,
    *,
    abiertas: int = 0,
    confirmadas: int = 0,
    tipo: str = "journal",
    lease_ttl: float | None = None,
) -> None:
    """Crea la base con los constructores PRODUCTIVOS del journal/locks.

    R6/REV-01: hasta R5 este helper creaba ``CREATE TABLE operations``. Esa tabla
    no existe en el producto, así que los tests probaban que el inventario leía
    lo que el test había inventado. Ahora el esquema lo define ``OperationJournal``
    (o ``DistributedLockManager``) y el test sólo elige el ESTADO.

    - ``abiertas``: transacciones que quedan ``pending``.
    - ``confirmadas``: transacciones que se confirman (para probar el corte OK).
    - ``lease_ttl``: si se pide ``locks.db``, TTL de la lease (>0 viva, <0 vencida).
    """

    async def _journal() -> None:
        journal = OperationJournal(db_path=ruta)
        await journal.open()
        try:
            for indice in range(abiertas):
                await journal.begin_transaction(description=f"abierta {indice}")
            for indice in range(confirmadas):
                tx = await journal.begin_transaction(description=f"confirmada {indice}")
                await journal.commit_transaction(tx)
        finally:
            await journal.close()

    async def _locks() -> None:
        locks = DistributedLockManager(db_path=ruta)
        await locks.initialize()
        try:
            await locks.acquire_lock("load-order", "agente", ttl=lease_ttl or 3600.0)
        finally:
            await locks.close()

    ruta.parent.mkdir(parents=True, exist_ok=True)
    if tipo == "locks" or lease_ttl is not None:
        asyncio.run(_locks())
    else:
        asyncio.run(_journal())


def test_inventario_ausente_cuando_no_hay_raiz(tmp_path: pathlib.Path) -> None:
    informe = legacy_state.inventariar_raiz(tmp_path / "no_existe")
    assert informe.existe is False
    assert informe.admisible is True, "una raíz inexistente no bloquea: no hay nada que perder"


def test_inventario_ok_con_base_sana(tmp_path: pathlib.Path) -> None:
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "locks.db", tipo="locks", lease_ttl=-1.0)
    informe = legacy_state.inventariar_raiz(raiz)
    estados = {b.ruta.name: b.estado for b in informe.bases}
    assert estados["locks.db"] == legacy_state.ESTADO_OK
    assert estados["journal.db"] == legacy_state.ESTADO_AUSENTE
    assert informe.admisible is True


def test_inventario_detecta_operaciones_pendientes_y_bloquea(tmp_path: pathlib.Path) -> None:
    """Un journal con operación no terminal NO admite el cutover."""
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "journal.db", abiertas=1)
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
    _crear_base(raiz / "locks.db", tipo="locks", lease_ttl=-1.0)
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
    _crear_base(raiz / "locks.db", tipo="locks", lease_ttl=-1.0)
    _crear_base(raiz / "journal.db", abiertas=0)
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
    # Constructor PRODUCTIVO: crea el esquema real completo (transactions +
    # journal_entries) con la base en WAL, como la deja el producto.
    # Al cerrar, SQLite compone el WAL y lo elimina: por eso la precondición se
    # afirma sobre el MODO de la base, no sobre la existencia de un archivo
    # efímero. El caso con ``-wal`` vivo se cubre en
    # ``tests/test_d01_r6_inventario_fiel_al_esquema.py``.
    _crear_base(raiz / "journal.db", confirmadas=1)
    ruta = raiz / "journal.db"
    conn = sqlite3.connect(f"file:{ruta}?mode=ro", uri=True)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal", (
            "precondición: la base debe estar en WAL, que es el modo del producto"
        )
    finally:
        conn.close()

    inventario = legacy_state.inventariar_estado_legado((raiz,))
    destino = tmp_path / "preservado"
    copiadas = legacy_state.preservar_estado_legado(inventario, destino)

    assert copiadas, "no se copió nada"
    copia = copiadas[0]
    verif = sqlite3.connect(f"file:{copia}?mode=ro", uri=True)
    try:
        filas = verif.execute("SELECT count(*) FROM transactions").fetchone()[0]
    finally:
        verif.close()
    assert filas == 1, "el backup perdió el commit confirmado"


def test_preservar_no_borra_ni_mueve_el_origen(tmp_path: pathlib.Path) -> None:
    raiz = tmp_path / ".skyclaw_backups"
    _crear_base(raiz / "locks.db", tipo="locks", lease_ttl=-1.0)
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
    _crear_base(raiz / "journal.db", abiertas=1)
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
    _crear_base(raiz / "journal.db", abiertas=1)

    real = cutover_admission.evaluar_admision
    monkeypatch.setattr(supervisor, "evaluar_admision", lambda: real((raiz,)))
    monkeypatch.setattr(supervisor, "create_rollback_components", _factory_que_no_debe_correr)

    with pytest.raises(CutoverNoAdmisibleError):
        supervisor.SupervisorAgent._init_rollback_components(type("S", (), {"_admision_del_cutover": None})())


def _factory_que_no_debe_correr(*args: object, **kwargs: object) -> None:
    raise AssertionError("se construyeron componentes mutantes pese al bloqueo")


# ===========================================================================
# 7. R7 — readmisión, restauración cross-CWD (A5 / REV-03) y alcance del sweep
# ===========================================================================


def test_r7_primer_arranque_cierre_y_readmision(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Guardrail 1: la autoridad NUEVA que crea el primer arranque no bloquea el segundo.

    Se ejerce el ciclo real: admisión → construcción productiva de journal y
    locks sobre ``lock_state_dir`` → TX confirmada y lease liberada → cierre →
    admisión otra vez. Con una raíz legada sana presente en el ``cwd``.
    """
    from sky_claw.app.core.cutover_admission import evaluar_admision
    from sky_claw.app.orchestrator.rollback_factory import create_rollback_components

    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_path / "estado"))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    _crear_base(cwd / ".skyclaw_backups" / "journal.db", confirmadas=1)

    async def _primer_arranque() -> None:
        componentes = create_rollback_components(SystemPaths.lock_state_dir(), snapshot_dir=tmp_path / "snaps")
        await componentes.journal.open()
        await componentes.lock_manager.initialize()
        try:
            tx = await componentes.journal.begin_transaction(description="primer arranque")
            await componentes.journal.commit_transaction(tx)
            await componentes.lock_manager.acquire_lock("load-order", "gui", ttl=30.0)
            await componentes.lock_manager.release_lock("load-order", "gui")
        finally:
            await componentes.lock_manager.close()
            await componentes.journal.close()

    assert evaluar_admision().admissible is True, "primer arranque"
    asyncio.run(_primer_arranque())
    assert (SystemPaths.lock_state_dir() / "journal.db").is_file()
    assert (SystemPaths.lock_state_dir() / "locks.db").is_file()
    segunda = evaluar_admision()
    assert segunda.admissible is True, f"la autoridad nueva bloqueó la readmisión: {segunda.inventario.bloqueos}"


_GUION_RESTAURACION = """\
import asyncio, hashlib, json, os, pathlib, sys
sys.path.insert(0, {raiz!r})
os.chdir(sys.argv[3])
from sky_claw.app.db.journal import OperationType
from sky_claw.app.orchestrator.rollback_factory import create_rollback_components
from sky_claw.app.orchestrator.supervisor import _base_de_coordinacion, _base_de_snapshots

salida = pathlib.Path(sys.argv[1])
rol = sys.argv[2]
objetivo = pathlib.Path(sys.argv[4])

async def main():
    comp = create_rollback_components(_base_de_coordinacion(), snapshot_dir=_base_de_snapshots())
    await comp.journal.open()
    await comp.snapshot_manager.initialize()
    if rol == "A":
        info = await comp.snapshot_manager.create_snapshot(objetivo)
        tx = await comp.journal.begin_transaction(description="tx de A")
        entrada = await comp.journal.begin_operation(
            agent_id="A", operation_type=OperationType.FILE_MODIFY, target_path=str(objetivo),
            transaction_id=tx, snapshot_path=str(info.snapshot_path), checksum=info.checksum,
        )
        await comp.journal.complete_operation(entrada)
        objetivo.write_bytes(b"MUTADO POR A A MEDIAS")
        salida.write_text(json.dumps({{
            "entrada": entrada, "tx": tx, "snapshot_path": str(info.snapshot_path),
            "base": str(_base_de_coordinacion()), "snapshots": str(_base_de_snapshots().resolve()),
        }}), encoding="utf-8")
        # Muerte ABRUPTA del proceso OS: sin finally, sin close, TX pendiente.
        os._exit(0)
    datos_a = json.loads(pathlib.Path(sys.argv[5]).read_text(encoding="utf-8"))
    resultado = await comp.rollback_manager.undo_operation(datos_a["entrada"])
    salida.write_text(json.dumps({{
        "success": resultado.success, "restored": resultado.entries_restored, "errors": list(resultado.errors),
        "sha": hashlib.sha256(objetivo.read_bytes()).hexdigest(),
        "base": str(_base_de_coordinacion()), "snapshots": str(_base_de_snapshots().resolve()),
    }}), encoding="utf-8")
    await comp.journal.close()

asyncio.run(main())
"""


def test_r7_rollback_cross_cwd_restaura_byte_exacto_desde_el_journal_compartido(tmp_path: pathlib.Path) -> None:
    """A5 / REV-03: separar ``snapshots/`` por CWD NO impide el rollback cross-CWD.

    A (cwd_a) toma snapshot, registra la operación en el journal COMPARTIDO,
    muta el archivo y MUERE abruptamente (``os._exit``, no una excepción). B
    (cwd_b, otra raíz de snapshots) abre el mismo journal y deshace la entrada
    de A: el archivo vuelve byte-exacto porque el journal guarda la ruta
    ABSOLUTA del snapshot. El wiring es el productivo de ``supervisor.py``.
    """
    guion = tmp_path / "restauracion.py"
    guion.write_text(_GUION_RESTAURACION.format(raiz=_RAIZ_REPO), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    entorno = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "SKYCLAW_ISOLATED": "1"}
    objetivo = tmp_path / "datos" / "Plugin.esp"
    objetivo.parent.mkdir()
    original = os.urandom(4096) + b"bytes originales"
    objetivo.write_bytes(original)
    salida_a, salida_b = tmp_path / "a.json", tmp_path / "b.json"
    for rol, cwd, salida in (("A", tmp_path / "cwd_a", salida_a), ("B", tmp_path / "cwd_b", salida_b)):
        cwd.mkdir()
        proceso = subprocess.Popen(  # noqa: S603 - argv fijo
            [sys.executable, str(guion), str(salida), rol, str(cwd), str(objetivo), str(salida_a)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=entorno,
            cwd=str(cwd),
        )
        _esperar_y_cosechar([proceso])

    a = json.loads(salida_a.read_text(encoding="utf-8"))
    b = json.loads(salida_b.read_text(encoding="utf-8"))
    assert os.path.samefile(a["base"], b["base"]), "A y B no compartieron journal"
    assert a["snapshots"] != b["snapshots"], "precondición: raíces de snapshots distintas por CWD"
    assert pathlib.Path(a["snapshot_path"]).is_relative_to(tmp_path / "cwd_a")
    assert b["success"] is True and b["restored"] == 1, b
    assert objetivo.read_bytes() == original, "la restauración cross-CWD no fue byte-exacta"
    assert b["sha"] == hashlib.sha256(original).hexdigest()


_GUION_SWEEP = """\
import asyncio, json, os, pathlib, sys, time
sys.path.insert(0, {raiz!r})
os.chdir(sys.argv[3])
from sky_claw.app.db.journal import OperationJournal
from sky_claw.app.orchestrator.supervisor import _base_de_coordinacion

salida = pathlib.Path(sys.argv[1])
rol = sys.argv[2]
senales = pathlib.Path(sys.argv[4])

async def main():
    base = _base_de_coordinacion()
    base.mkdir(parents=True, exist_ok=True)
    journal = OperationJournal(db_path=base / "journal.db")
    if rol == "A":
        await journal.open()
        tx = await journal.begin_transaction(description="TX viva de A")
        salida.write_text(json.dumps({{"tx": tx, "base": str(base)}}), encoding="utf-8")
        (senales / "a_lista").write_text("ok", encoding="utf-8")
        while not (senales / "b_termino").exists():
            await asyncio.sleep(0.02)
        await journal.close()
    else:
        while not (senales / "a_lista").exists():
            time.sleep(0.02)
        await journal.open()  # dispara sweep_stale_pending sobre la base compartida
        await journal.close()
        salida.write_text(json.dumps({{"base": str(base)}}), encoding="utf-8")
        (senales / "b_termino").write_text("ok", encoding="utf-8")

asyncio.run(main())
"""


def test_r7_el_sweep_de_otro_proceso_no_terminaliza_una_tx_reciente(tmp_path: pathlib.Path) -> None:
    """R-A (alcance verificado, DOS procesos OS con ``cwd`` distinto): el
    ``open()`` de B sobre el journal compartido NO barre la TX PENDING reciente
    de A, que sigue viva.

    El sweep es por antigüedad pura: una TX VIVA de más de 24 h SÍ sería
    terminalizada por el arranque de cualquier otra instancia. Ese límite está
    documentado (``docs/operations/d01_cutover_base_de_coordinacion.md`` §8) y
    adjudicado como condición del gate NGIO; este test fija la mitad que sí se
    garantiza, para que un cambio del umbral no pase en silencio. No prueba
    nada sobre TX vivas de más de 24 h.
    """
    guion = tmp_path / "sweep.py"
    guion.write_text(_GUION_SWEEP.format(raiz=_RAIZ_REPO), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    senales = tmp_path / "senales"
    senales.mkdir()
    entorno = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "SKYCLAW_ISOLATED": "1"}
    salidas = {rol: tmp_path / f"{rol}.json" for rol in ("A", "B")}
    with _hijos_cosechados() as procesos:
        for rol in ("A", "B"):
            cwd = tmp_path / f"cwd_{rol}"
            cwd.mkdir()
            procesos.append(
                subprocess.Popen(  # noqa: S603 - argv fijo
                    [sys.executable, str(guion), str(salidas[rol]), rol, str(cwd), str(senales)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=entorno,
                    cwd=str(cwd),
                )
            )
        _esperar_y_cosechar(procesos)

    a = json.loads(salidas["A"].read_text(encoding="utf-8"))
    b = json.loads(salidas["B"].read_text(encoding="utf-8"))
    assert os.path.samefile(a["base"], b["base"]), "A y B no compartieron journal"
    conn = sqlite3.connect(pathlib.Path(a["base"]) / "journal.db")
    try:
        estado = conn.execute("SELECT status FROM transactions WHERE transaction_id = ?", (a["tx"],)).fetchone()[0]
        recibos = conn.execute("SELECT count(*) FROM stale_pending_sweep_receipts").fetchone()[0]
    finally:
        conn.close()
    assert estado == "pending", "el arranque de B terminalizó la TX viva y reciente de A"
    assert recibos == 0


# ===========================================================================
# 8. R7 — censo ENUMERADO de quién construye coordinación (journal / locks)
# ===========================================================================

#: Todo sitio productivo que construye un ``DistributedLockManager``, un
#: ``OperationJournal`` o la factory de rollback, con la base que usa. Igualdad
#: literal: un constructor nuevo (p. ej. una superficie que llega con un merge de
#: main) rompe el test hasta que se decide sobre qué autoridad opera. Es la
#: receta de AGENTS.md: el lock cross-process sólo excluye si TODOS los
#: mutadores abren la MISMA base, y eso se enumera, no se muestrea.
_CONSTRUCTORES_DE_COORDINACION: dict[str, tuple[int, str]] = {
    # base genérica: recibe la base del llamador (supervisor → lock_state_dir).
    "sky_claw/app/orchestrator/rollback_factory.py": (2, "parametro"),
    "sky_claw/app/orchestrator/supervisor.py": (1, "lock_state_dir"),
    # ToolsInstaller, LOOT del agente y journal del agente: `_LOCK_STAGING_DIR`.
    "sky_claw/app_context.py": (3, "lock_state_dir"),
    # Dominios propios, ya durables por usuario y separados a propósito.
    "sky_claw/local/native_parallax/output_writer.py": (1, "runtime_state_dir/salida"),
    "sky_claw/local/tools/dyndolod_workspace.py": (1, "runtime_state_dir/etapa9"),
}
_CLASES_DE_COORDINACION = {"DistributedLockManager", "OperationJournal", "create_rollback_components"}


def _contar_constructores() -> dict[str, int]:
    import ast

    raiz = pathlib.Path(_RAIZ_REPO)
    conteo: dict[str, int] = {}
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        n = 0
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call):
                f = nodo.func
                nombre = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                n += nombre in _CLASES_DE_COORDINACION
        if n:
            conteo[archivo.relative_to(raiz).as_posix()] = n
    return conteo


def test_r7_censo_de_constructores_de_coordinacion_congelado() -> None:
    esperado = {modulo: cantidad for modulo, (cantidad, _) in _CONSTRUCTORES_DE_COORDINACION.items()}
    assert _contar_constructores() == esperado


def test_r7_el_agente_y_el_supervisor_resuelven_la_misma_base(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Las dos entradas de ``lock_state_dir`` del censo resuelven al MISMO lugar."""
    from sky_claw import app_context
    from sky_claw.app.orchestrator import supervisor

    monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_path / "estado"))
    monkeypatch.chdir(tmp_path)
    assert pathlib.Path(os.fspath(app_context._LOCK_STAGING_DIR)) == supervisor._base_de_coordinacion()
    assert supervisor._base_de_coordinacion() == SystemPaths.lock_state_dir()


# ===========================================================================
# 9. R7 — la admisión del arranque no bloquea el event loop (hilo de #1043,
#    app_context.py:1473) y un stop() durante la admisión invalida el arranque
# ===========================================================================


def _args_minimos(tmp_path: pathlib.Path) -> object:
    import argparse

    return argparse.Namespace(
        db_path=str(tmp_path / "test.db"),
        mo2_root=tmp_path / "MO2",
        staging_dir=tmp_path / "staging",
        provider="ollama",
        operator_chat_id=None,
        loot_exe=None,
        install_dir=None,
        mode="cli",
    )


async def test_r7_la_admision_del_arranque_corre_fuera_del_event_loop(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El inventario abre bases y recorre ``snapshots/``: en el loop, congela
    ``stop()``, cancelaciones y timeouts mientras dura."""
    import threading

    from sky_claw import app_context
    from sky_claw.app.core.cutover_admission import evaluar_admision

    hilos: list[int] = []

    def _admision_observada() -> object:
        hilos.append(threading.get_ident())
        return evaluar_admision((tmp_path / "sin_estado_legado",))

    monkeypatch.setattr(app_context, "evaluar_admision", _admision_observada)
    ctx = app_context.AppContext(_args_minimos(tmp_path))
    corrio: list[bool] = []

    async def _operacion() -> None:
        corrio.append(True)

    await ctx._run_startup(_operacion, publishes_full=False)

    assert corrio == [True]
    assert hilos and hilos[0] != threading.get_ident(), "la admisión corrió en el hilo del event loop"


async def test_r7_stop_durante_la_admision_invalida_el_arranque(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Edge case que abre el offload: durante la admisión todavía no hay
    ``_active_startup_task``, así que ``stop()`` no puede cancelarlo. Al volver,
    el arranque tiene que ver la época nueva y NO construir nada."""
    import threading

    from sky_claw import app_context
    from sky_claw.app.core.cutover_admission import evaluar_admision

    entro = threading.Event()
    liberar = threading.Event()

    def _admision_lenta() -> object:
        entro.set()
        liberar.wait(timeout=30)
        return evaluar_admision((tmp_path / "sin_estado_legado",))

    monkeypatch.setattr(app_context, "evaluar_admision", _admision_lenta)
    ctx = app_context.AppContext(_args_minimos(tmp_path))
    ctx._startup_shutdown_timeout_s = 1.0
    corrio: list[bool] = []

    async def _operacion() -> None:
        corrio.append(True)

    arranque = asyncio.create_task(ctx._run_startup(_operacion, publishes_full=False))
    parada: asyncio.Task[None] | None = None
    try:
        await asyncio.wait_for(asyncio.to_thread(entro.wait, 30), timeout=35)
        # stop() avanza la época y después espera el `_lifecycle_lock` que el
        # arranque sostiene durante la admisión: es el orden real.
        parada = asyncio.create_task(ctx.stop())
        while not ctx._stopping:
            await asyncio.sleep(0.01)
    finally:
        liberar.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(arranque, timeout=30)
    assert parada is not None
    await asyncio.wait_for(parada, timeout=30)
    assert corrio == [], "el arranque construyó superficies después de un stop()"


async def test_r7_stop_no_queda_colgado_si_la_admision_no_vuelve(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inventario colgado (VFS/unidad bloqueada): stop() igual termina.

    El arranque sostiene `_lifecycle_lock` mientras espera la admisión y
    stop() espera ese lock: si la espera no observa la época, un inventario
    que no vuelve cuelga el apagado. La admisión sigue sin autorizar nada.
    """
    import threading

    from sky_claw import app_context

    entro = threading.Event()
    nunca = threading.Event()

    def _admision_colgada() -> object:
        entro.set()
        nunca.wait(timeout=60)
        raise AssertionError("la admisión colgada no debía completarse")

    monkeypatch.setattr(app_context, "evaluar_admision", _admision_colgada)
    ctx = app_context.AppContext(_args_minimos(tmp_path))
    ctx._startup_shutdown_timeout_s = 1.0
    corrio: list[bool] = []

    async def _operacion() -> None:
        corrio.append(True)

    arranque = asyncio.create_task(ctx._run_startup(_operacion, publishes_full=False))
    try:
        await asyncio.wait_for(asyncio.to_thread(entro.wait, 30), timeout=35)
        await asyncio.wait_for(ctx.stop(), timeout=15)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(arranque, timeout=15)
    finally:
        nunca.set()
    assert corrio == []


# ===========================================================================
# 10. R7 — el Supervisor construido desde código ASYNC no bloquea el loop
#     (hallazgo Codex P1 sobre 885db4e5: la GUI construye `SupervisorAgent`
#     dentro de `async _bootstrap()`, y su admisión síncrona congelaba NiceGUI)
# ===========================================================================


def test_r7_el_supervisor_acepta_una_admision_ya_evaluada_sin_reevaluar(monkeypatch: pytest.MonkeyPatch) -> None:
    """El llamador async evalúa fuera del loop y la entrega: el ctor no vuelve a inventariar."""
    from sky_claw.app.core.cutover_admission import AdmisionCutover
    from sky_claw.app.core.legacy_state import InventarioLegado
    from sky_claw.app.orchestrator import supervisor

    def _no_debe_inventariar() -> None:
        raise AssertionError("el supervisor re-inventarió en el loop pese a recibir la admisión")

    construidos: list[bool] = []
    monkeypatch.setattr(supervisor, "evaluar_admision", _no_debe_inventariar)
    monkeypatch.setattr(
        supervisor, "create_rollback_components", lambda *a, **k: construidos.append(True) or _Componentes()
    )

    falso_self = type(
        "S",
        (),
        {
            "_admision_del_cutover": AdmisionCutover(admissible=True, inventario=InventarioLegado()),
            "_db_lifecycle": None,
        },
    )()
    supervisor.SupervisorAgent._init_rollback_components(falso_self)
    assert construidos == [True]


def test_r7_el_supervisor_rechaza_una_admision_no_admisible_sin_construir(monkeypatch: pytest.MonkeyPatch) -> None:
    from sky_claw.app.core.cutover_admission import AdmisionCutover, CutoverNoAdmisibleError
    from sky_claw.app.core.legacy_state import InventarioLegado
    from sky_claw.app.orchestrator import supervisor

    monkeypatch.setattr(supervisor, "create_rollback_components", _factory_que_no_debe_correr)
    no_admisible = AdmisionCutover(admissible=False, inventario=InventarioLegado(errores=("x",)), motivo="M")
    falso_self = type("S", (), {"_admision_del_cutover": no_admisible})()
    with pytest.raises(CutoverNoAdmisibleError):
        supervisor.SupervisorAgent._init_rollback_components(falso_self)


def test_r7_el_supervisor_rechaza_una_admision_que_no_es_tal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un objeto cualquiera con `exigir()` no autoriza: fail-closed por tipo."""
    from sky_claw.app.orchestrator import supervisor

    monkeypatch.setattr(supervisor, "create_rollback_components", _factory_que_no_debe_correr)
    impostor = type("Impostor", (), {"admissible": True, "exigir": lambda self: None})()
    falso_self = type("S", (), {"_admision_del_cutover": impostor})()
    with pytest.raises(TypeError):
        supervisor.SupervisorAgent._init_rollback_components(falso_self)


class _Componentes:
    journal = snapshot_manager = rollback_manager = lock_manager = path_validator = None


def test_r7_toda_construccion_async_del_supervisor_entrega_la_admision() -> None:
    """Censo por AST: un `SupervisorAgent(...)` dentro de una función `async` (el loop
    vivo de la GUI, hoy `_bootloader._bootstrap`) DEBE pasar `admision_del_cutover`,
    evaluada fuera del loop; si no, el ctor inventaría en el event loop."""
    import ast

    raiz = pathlib.Path(_RAIZ_REPO)
    sitios: dict[str, bool] = {}
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, ast.AsyncFunctionDef):
                continue
            for nodo in ast.walk(funcion):
                if isinstance(nodo, ast.Call) and getattr(nodo.func, "id", None) == "SupervisorAgent":
                    clave = f"{archivo.relative_to(raiz).as_posix()}:{funcion.name}"
                    sitios[clave] = any(k.arg == "admision_del_cutover" for k in nodo.keywords)
    assert sitios == {"sky_claw/app/gui/_bootloader.py:_bootstrap": True}, sitios


async def test_r7_stop_entre_el_fin_de_la_admision_y_su_lectura_invalida_el_arranque(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La admisión TERMINA y, antes de que el arranque la lea, stop() avanza la época:
    el resultado ya no autoriza nada (no se registra `_active_startup_task`)."""
    from sky_claw import app_context
    from sky_claw.app.core.cutover_admission import evaluar_admision

    ctx = app_context.AppContext(_args_minimos(tmp_path))

    def _admision_que_ve_un_stop() -> object:
        resultado = evaluar_admision((tmp_path / "sin_estado_legado",))
        ctx._stop_epoch += 1  # stop() llegó mientras se completaba
        return resultado

    monkeypatch.setattr(app_context, "evaluar_admision", _admision_que_ve_un_stop)
    with pytest.raises(asyncio.CancelledError):
        await ctx._esperar_admision_del_cutover(ctx._stop_epoch)


def test_r7_cada_constructor_de_coordinacion_usa_la_base_durable() -> None:
    """El censo cuenta constructores; éste verifica la BASE de cada uno, en los cinco dominios.

    Cambiar sólo el ``db_path`` de un constructor (p. ej. el lock del ToolsInstaller a
    ``.skyclaw_backups/locks.db``, o el directorio de etapa 9) dejaría verde al conteo.
    Para cada sitio se exige que el argumento de base nombre su variable de base y que
    esa variable, dentro de la MISMA función, salga de la fuente durable de su dominio.
    """
    import ast

    raiz = pathlib.Path(_RAIZ_REPO)
    # módulo -> (nombre que debe aparecer en el argumento, origen exigido de ese nombre o None)
    esperado: dict[str, tuple[str, str | None]] = {
        "sky_claw/app_context.py": ("_LOCK_STAGING_DIR", None),
        "sky_claw/app/orchestrator/supervisor.py": ("_base_de_coordinacion", None),
        "sky_claw/app/orchestrator/rollback_factory.py": ("backup_path", "pathlib.Path(backup_dir)"),
        "sky_claw/local/native_parallax/output_writer.py": ("directorio", "ruta_de_estado_de_salida(base)"),
        "sky_claw/local/tools/dyndolod_workspace.py": ("directorio", "ruta_de_estado_de_etapa9(base)"),
    }
    assert set(esperado) == set(_CONSTRUCTORES_DE_COORDINACION), "el censo y esta receta deben cubrir lo mismo"
    for modulo, (nombre, origen) in esperado.items():
        arbol = ast.parse((raiz / modulo).read_text(encoding="utf-8"))
        sitios = 0
        for funcion in ast.walk(arbol):
            if not isinstance(funcion, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            asignaciones = {
                t.id: ast.unparse(n.value)
                for n in ast.walk(funcion)
                if isinstance(n, ast.Assign)
                for t in n.targets
                if isinstance(t, ast.Name)
            }
            for nodo in ast.walk(funcion):
                if not isinstance(nodo, ast.Call):
                    continue
                llamado = nodo.func.id if isinstance(nodo.func, ast.Name) else getattr(nodo.func, "attr", None)
                if (
                    llamado not in _CLASES_DE_COORDINACION
                    or modulo == "sky_claw/app/orchestrator/rollback_factory.py"
                    and llamado == "create_rollback_components"
                ):
                    continue
                sitios += 1
                argumentos = [*nodo.args, *(k.value for k in nodo.keywords if k.arg in {"db_path", "backup_dir"})]
                textos = [ast.unparse(a) for a in argumentos]
                assert any(nombre in t for t in textos), f"{modulo}:{nodo.lineno} no usa {nombre}: {textos}"
                if origen is not None:
                    assert asignaciones.get(nombre) == origen, (
                        f"{modulo}:{nodo.lineno} {nombre} = {asignaciones.get(nombre)!r}, se esperaba {origen!r}"
                    )
        assert sitios == _CONSTRUCTORES_DE_COORDINACION[modulo][0], (modulo, sitios)
