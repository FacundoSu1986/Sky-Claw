"""D-09 — «deshecho» se informa sólo si el archivo volvió a como estaba.

El fallo de un deshacer quedaba registrado como ``ROLLED_BACK``, que es también
la marca de «ya se deshizo». El reintento leía esa marca y contestaba
``success=True`` con el archivo todavía modificado; por agente era peor, porque
salteaba la operación fallida y deshacía la anterior. Y sin copia previa nadie
tocaba el disco, pero el resultado decía «éxito, 1 archivo eliminado».

La matriz recorre ``OperationType`` entero por las dos entradas públicas y por
los dos caminos internos (``plugins.txt`` va por la reserva de load-order), con
journal y copias reales: un tipo nuevo entra solo.
"""

from __future__ import annotations

import logging
import pathlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from unittest.mock import AsyncMock

import pytest

from sky_claw.app.core.db_lifecycle import DatabaseLifecycleConfig, DatabaseLifecycleManager
from sky_claw.app.db.journal import JournalEntry, OperationJournal, OperationStatus, OperationType
from sky_claw.app.db.load_order_coordination import LoadOrderCoordination, estado_reserva
from sky_claw.app.db.rollback_manager import RollbackManager, RollbackResult
from sky_claw.app.db.snapshot_manager import FileSnapshotManager


@pytest.fixture
async def journal(tmp_path: pathlib.Path) -> AsyncIterator[OperationJournal]:
    """Journal con lifecycle, como los de producción."""
    lifecycle = DatabaseLifecycleManager(db_paths=[], config=DatabaseLifecycleConfig(enable_signal_handlers=False))
    journal = OperationJournal(tmp_path / "journal.db", lifecycle=lifecycle)
    await journal.open()
    yield journal
    await journal.close()
    await lifecycle.shutdown_all()


@pytest.fixture
def copias(tmp_path: pathlib.Path) -> FileSnapshotManager:
    return FileSnapshotManager(tmp_path / "copias")


def _escribir(ruta: pathlib.Path, contenido: str | None) -> None:
    if contenido is None:
        ruta.unlink(missing_ok=True)
    else:
        ruta.write_text(contenido, encoding="utf-8")


def _en_el_log(caplog: pytest.LogCaptureFixture, motivo: str) -> bool:
    """``SyncEngine`` sólo anota ``success`` y el id: si el motivo no está en el log, se pierde."""
    motivo = motivo.removeprefix("snapshot_restore: ")
    return any(r.levelno >= logging.ERROR and motivo in r.getMessage() for r in caplog.records)


def _leer(ruta: pathlib.Path) -> str | None:
    return ruta.read_text(encoding="utf-8") if ruta.exists() else None


@dataclass(frozen=True)
class _Operacion:
    id: int
    agente: str
    archivo: pathlib.Path
    copia: pathlib.Path | None

    def perder_copia(self) -> None:
        assert self.copia is not None
        self.copia.rename(self.copia.with_name(self.copia.name + ".perdida"))

    def recuperar_copia(self) -> None:
        assert self.copia is not None
        self.copia.with_name(self.copia.name + ".perdida").rename(self.copia)


async def _operar(
    journal: OperationJournal,
    copias: FileSnapshotManager,
    archivo: pathlib.Path,
    *,
    tipo: OperationType = OperationType.FILE_MODIFY,
    antes: str | None = "ANTES",
    despues: str | None = "DESPUES",
    con_copia: bool = True,
    agente: str = "agente",
) -> _Operacion:
    """Una operación completada que llevó ``archivo`` de ``antes`` a ``despues``."""
    archivo.parent.mkdir(parents=True, exist_ok=True)
    _escribir(archivo, antes)
    copia = pathlib.Path((await copias.create_snapshot(archivo)).snapshot_path) if con_copia else None
    entrada = await journal.begin_operation(
        agent_id=agente,
        operation_type=tipo,
        target_path=str(archivo),
        transaction_id=await journal.begin_transaction(description="prueba", agent_id=agente),
        snapshot_path=str(copia) if copia else None,
    )
    _escribir(archivo, despues)
    await journal.complete_operation(entrada)
    return _Operacion(entrada, agente, archivo, copia)


async def _entrada(journal: OperationJournal, operacion: _Operacion) -> JournalEntry:
    entrada = await journal.get_operation_by_id(operacion.id)
    assert entrada is not None
    return entrada


_ENTRADAS: dict[str, Callable[[RollbackManager, _Operacion], Awaitable[RollbackResult]]] = {
    "por-id": lambda gestor, op: gestor.undo_operation(op.id),
    "por-agente": lambda gestor, op: gestor.undo_last_operation(op.agente),
}

#: (contenido previo, qué pasó con su copia). ``None`` = no existía.
_PREVIOS: tuple[tuple[str | None, str], ...] = (
    ("ANTES", "utilizable"),
    ("ANTES", "perdida"),
    ("ANTES", "ninguna"),
    (None, "ninguna"),
)
#: Una celda por test: un deshacer fallido de ``plugins.txt`` deja tomada la reserva, y la
#: celda siguiente fallaría por eso.
_MATRIZ = [
    pytest.param(tipo, antes, copia, despues, id=f"{tipo.value}-{antes}-copia_{copia}-{despues}")
    for tipo in OperationType
    for antes, copia in _PREVIOS
    for despues in ("DESPUES", None)
    # Contradictorio: crear un archivo afirma que no existía.
    if not (tipo is OperationType.FILE_CREATE and antes is not None and copia == "ninguna")
]


@pytest.mark.parametrize("nombre", ["mod.esp", "plugins.txt"])
@pytest.mark.parametrize("entrada_publica", _ENTRADAS)
@pytest.mark.parametrize(("tipo", "antes", "copia", "despues"), _MATRIZ)
async def test_exito_significa_que_el_archivo_volvio_a_como_estaba(
    journal: OperationJournal,
    copias: FileSnapshotManager,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    tipo: OperationType,
    antes: str | None,
    copia: str,
    despues: str | None,
    entrada_publica: str,
    nombre: str,
) -> None:
    gestor = RollbackManager(journal, copias)
    op = await _operar(
        journal, copias, tmp_path / nombre, tipo=tipo, antes=antes, despues=despues, con_copia=copia != "ninguna"
    )
    if copia == "perdida":
        op.perder_copia()

    primero = await _ENTRADAS[entrada_publica](gestor, op)

    nada_que_deshacer = tipo is OperationType.FILE_CREATE and antes is None and despues is None
    assert primero.success is (copia == "utilizable" or nada_que_deshacer), primero
    assert primero.success or _en_el_log(caplog, primero.errors[0])
    assert primero.files_deleted == 0, "el gestor no borra archivos"
    tras_el_primero = _leer(op.archivo)
    assert tras_el_primero == (antes if primero.success else despues)

    # Aunque la causa desaparezca, reintentar no restaura por su cuenta: el
    # archivo pudo cambiar después y la copia lo pisaría.
    if copia == "perdida":
        op.recuperar_copia()
    segundo = await _ENTRADAS[entrada_publica](gestor, op)

    assert _leer(op.archivo) == tras_el_primero
    # Por agente, tras un éxito ya no queda ninguna operación por deshacer.
    assert segundo.success is (primero.success and entrada_publica == "por-id"), segundo
    deshecha = (await _entrada(journal, op)).status is OperationStatus.ROLLED_BACK
    assert deshecha is primero.success, "el historial dice «deshecho» sólo si lo está"


@pytest.mark.parametrize("entrada_publica", _ENTRADAS)
async def test_el_reintento_explica_por_que_y_donde_esta_la_copia(
    journal: OperationJournal, copias: FileSnapshotManager, tmp_path: pathlib.Path, entrada_publica: str
) -> None:
    gestor = RollbackManager(journal, copias)
    op = await _operar(journal, copias, tmp_path / "mod.esp")
    op.perder_copia()
    primero = await _ENTRADAS[entrada_publica](gestor, op)
    op.recuperar_copia()

    segundo = await _ENTRADAS[entrada_publica](gestor, op)

    assert (segundo.success, segundo.transaction_id, segundo.entries_restored) == (False, op.id, 0)
    assert primero.errors[0] in segundo.errors[0]
    assert str(op.copia) in segundo.errors[0]


@pytest.mark.parametrize("nombre", ["mod.esp", "plugins.txt"])
async def test_el_primer_fallo_ya_dice_la_causa(
    journal: OperationJournal, copias: FileSnapshotManager, tmp_path: pathlib.Path, nombre: str
) -> None:
    """En ``plugins.txt``, el aviso de la reserva se suma a la causa: no la reemplaza."""
    op = await _operar(journal, copias, tmp_path / nombre)
    op.perder_copia()

    primero = await RollbackManager(journal, copias).undo_operation(op.id)

    assert not primero.success
    assert str(op.copia) in primero.errors[0]


async def test_reintentar_por_agente_no_deshace_la_operacion_anterior(
    journal: OperationJournal, copias: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    gestor = RollbackManager(journal, copias)
    anterior = await _operar(journal, copias, tmp_path / "anterior.esp")
    ultima = await _operar(journal, copias, tmp_path / "ultima.esp")
    ultima.perder_copia()
    assert not (await gestor.undo_last_operation("agente")).success

    reintento = await gestor.undo_last_operation("agente")

    assert (reintento.success, reintento.transaction_id) == (False, ultima.id)
    assert _leer(anterior.archivo) == "DESPUES"
    assert (await _entrada(journal, anterior)).status is OperationStatus.COMPLETED


async def test_el_fallo_de_deshacer_conserva_la_evidencia_de_la_operacion(
    journal: OperationJournal, copias: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Es el orden de ``SyncEngine``: marca la operación como fallida y después la deshace."""
    op = await _operar(journal, copias, tmp_path / "mod.esp")
    await journal.fail_operation(op.id, error="la descarga se cortó", metadata={"mod": "SkyUI"})
    op.perder_copia()

    await RollbackManager(journal, copias).undo_operation(op.id)

    entrada = await _entrada(journal, op)
    assert entrada.status is OperationStatus.FAILED
    assert entrada.metadata is not None
    assert (entrada.metadata["error"], entrada.metadata["mod"]) == ("la descarga se cortó", "SkyUI")


async def test_un_archivo_creado_que_despues_se_quita_a_mano_se_puede_cerrar(
    journal: OperationJournal, copias: FileSnapshotManager, tmp_path: pathlib.Path
) -> None:
    """Sin copia el gestor no tocó nada, así que el reintento vuelve a mirar el disco."""
    gestor = RollbackManager(journal, copias)
    op = await _operar(
        journal, copias, tmp_path / "nuevo.esp", tipo=OperationType.FILE_CREATE, antes=None, con_copia=False
    )
    primero = await gestor.undo_operation(op.id)
    assert not primero.success and str(op.archivo) in primero.errors[0]
    assert (await _entrada(journal, op)).status is OperationStatus.COMPLETED

    op.archivo.unlink()

    assert (await gestor.undo_operation(op.id)).success
    assert (await _entrada(journal, op)).status is OperationStatus.ROLLED_BACK


@pytest.mark.parametrize("con_copia", [True, False])
async def test_una_ruta_relativa_no_se_da_por_deshecha(
    journal: OperationJournal,
    copias: FileSnapshotManager,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    con_copia: bool,
) -> None:
    """Contra otra carpeta actual, la misma ruta nombra otro archivo: no se sabe cuál deshacer."""
    trabajo, otra = tmp_path / "trabajo", tmp_path / "otra"
    trabajo.mkdir()
    otra.mkdir()
    monkeypatch.chdir(trabajo)
    op = await _operar(
        journal,
        copias,
        pathlib.Path("nuevo.esp"),
        tipo=OperationType.FILE_MODIFY if con_copia else OperationType.FILE_CREATE,
        antes="ANTES" if con_copia else None,
        con_copia=con_copia,
    )
    monkeypatch.chdir(otra)

    resultado = await RollbackManager(journal, copias).undo_operation(op.id)

    assert not resultado.success and "nuevo.esp" in resultado.errors[0]
    assert _en_el_log(caplog, resultado.errors[0])
    assert (await _entrada(journal, op)).status is OperationStatus.COMPLETED
    assert _leer(trabajo / "nuevo.esp") == "DESPUES"
    assert list(otra.iterdir()) == [], "no se escribe en una carpeta que no es la de la operación"


async def test_no_poder_mirar_el_archivo_no_es_que_no_exista(
    journal: OperationJournal, copias: FileSnapshotManager, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    op = await _operar(
        journal, copias, tmp_path / "nuevo.esp", tipo=OperationType.FILE_CREATE, antes=None, con_copia=False
    )
    lstat = pathlib.Path.lstat

    def _sin_permiso(ruta: pathlib.Path) -> object:
        if ruta == op.archivo:
            raise PermissionError("acceso denegado")
        return lstat(ruta)

    monkeypatch.setattr(pathlib.Path, "lstat", _sin_permiso)

    resultado = await RollbackManager(journal, copias).undo_operation(op.id)

    assert not resultado.success
    assert (await _entrada(journal, op)).status is OperationStatus.COMPLETED


async def test_una_entrada_desaparecida_no_deja_bloqueado_el_orden_de_carga(
    journal: OperationJournal,
    copias: FileSnapshotManager,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    op = await _operar(journal, copias, tmp_path / "plugins.txt")
    vieja = await _entrada(journal, op)
    monkeypatch.setattr(journal, "get_operation_by_id", AsyncMock(side_effect=[vieja, None]))

    resultado = await RollbackManager(journal, copias).undo_operation(op.id)

    assert "ya no está en el historial" in resultado.errors[0]
    assert _en_el_log(caplog, resultado.errors[0])
    assert (await estado_reserva()).token is None


@pytest.mark.parametrize("hallada", ["desaparecida", "ya-deshecha", "con-deshacer-fallido"])
async def test_load_order_relee_la_entrada_y_no_inventa_un_exito(
    journal: OperationJournal,
    copias: FileSnapshotManager,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    hallada: str,
) -> None:
    """Mientras espera la reserva de load-order, otro flujo pudo resolver la misma entrada."""
    gestor = RollbackManager(journal, copias)
    op = await _operar(journal, copias, tmp_path / "plugins.txt")
    vieja = await _entrada(journal, op)
    al_releer = {
        "desaparecida": None,
        "ya-deshecha": replace(vieja, status=OperationStatus.ROLLED_BACK),
        "con-deshacer-fallido": replace(
            vieja, status=OperationStatus.FAILED, metadata={"deshacer_fallido": "disco lleno"}
        ),
    }[hallada]
    monkeypatch.setattr(journal, "get_operation_by_id", AsyncMock(side_effect=[vieja, al_releer]))

    resultado = await gestor.undo_operation(op.id)

    assert resultado.success is (hallada == "ya-deshecha")
    assert resultado.success or resultado.errors
    assert _leer(op.archivo) == "DESPUES"


@pytest.mark.parametrize(
    ("hallada", "causa"), [("desaparecida", "ya no está en el historial"), ("con-deshacer-fallido", "disco lleno")]
)
async def test_si_ademas_falla_liberar_la_reserva_la_causa_sigue_primero(
    journal: OperationJournal,
    copias: FileSnapshotManager,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    hallada: str,
    causa: str,
) -> None:
    op = await _operar(journal, copias, tmp_path / "plugins.txt")
    vieja = await _entrada(journal, op)
    fallida = replace(vieja, status=OperationStatus.FAILED, metadata={"deshacer_fallido": "disco lleno"})
    al_releer = None if hallada == "desaparecida" else fallida
    monkeypatch.setattr(journal, "get_operation_by_id", AsyncMock(side_effect=[vieja, al_releer]))
    monkeypatch.setattr(LoadOrderCoordination, "_cerrar_reserva", AsyncMock(side_effect=OSError("base ocupada")))

    resultado = await RollbackManager(journal, copias).undo_operation(op.id)

    assert not resultado.success
    assert causa in resultado.errors[0] and "base ocupada" in resultado.errors[-1]


async def test_si_tampoco_se_puede_registrar_el_fallo_informa_los_dos(
    journal: OperationJournal, copias: FileSnapshotManager, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    op = await _operar(journal, copias, tmp_path / "mod.esp")
    op.perder_copia()
    for escritura in ("mark_rolled_back", "fail_operation"):
        monkeypatch.setattr(journal, escritura, AsyncMock(side_effect=OSError("disco lleno")))

    resultado = await RollbackManager(journal, copias).undo_operation(op.id)

    assert not resultado.success
    assert len(resultado.errors) == 2 and "disco lleno" in resultado.errors[1]
