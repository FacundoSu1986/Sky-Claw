"""REV-03: la retención de snapshots no borra el material de una TX que puede estar viva.

Propiedad del mecanismo: *la retención sólo respeta el rollback si TODOS los
caminos que borran consultan la ventana*. Ninguna operación real dura más de
``UMBRAL_PENDING_HUERFANA_HORAS`` (decisión del propietario, 2026-12-04), así
que una carpeta de snapshots con fecha dentro de esa ventana puede tener el
material de una TX abierta y no se borra, ni por antigüedad, ni por tamaño, ni
por patrón. La protección vive dentro del gestor: participa por construcción
todo sitio que lo instancie, con o sin journal a mano.
"""

from __future__ import annotations

import ast
import pathlib
from datetime import UTC, datetime, timedelta

import pytest

from sky_claw.app.db import snapshot_manager as modulo
from sky_claw.app.db.journal import UMBRAL_PENDING_HUERFANA_HORAS
from sky_claw.app.db.snapshot_manager import FileSnapshotManager


def _carpeta(base: pathlib.Path, dias_atras: int, nombre: str = "copia.txt", tam: int = 64) -> pathlib.Path:
    fecha = (datetime.now(UTC) - timedelta(days=dias_atras)).strftime("%Y-%m-%d")
    carpeta = base / fecha
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / nombre).write_bytes(b"x" * tam)
    return carpeta


@pytest.fixture
async def manager(tmp_path: pathlib.Path):
    m = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await m.initialize()
    return m


# ---------------------------------------------------------------------------
# Los tres caminos que borran
# ---------------------------------------------------------------------------


async def test_la_retencion_por_antiguedad_no_borra_la_carpeta_de_hoy(manager: FileSnapshotManager) -> None:
    hoy = _carpeta(manager._snapshot_dir, 0)
    vieja = _carpeta(manager._snapshot_dir, 3)

    await manager.cleanup_old_snapshots(days_old=0)

    assert (hoy / "copia.txt").is_file(), "se borró material dentro de la ventana de TX viva"
    assert not vieja.exists(), "la retención dejó de borrar lo que está fuera de la ventana"


async def test_el_limite_de_tamano_no_borra_la_carpeta_de_hoy(tmp_path: pathlib.Path) -> None:
    m = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots", max_size_mb=0)
    await m.initialize()
    hoy = _carpeta(m._snapshot_dir, 0, tam=4096)
    vieja = _carpeta(m._snapshot_dir, 3, tam=4096)

    await m._enforce_size_limit()

    assert (hoy / "copia.txt").is_file(), "el límite de tamaño borró material dentro de la ventana"
    assert not vieja.exists(), "el límite de tamaño dejó de borrar lo que está fuera de la ventana"


async def test_la_limpieza_por_patron_no_borra_dentro_de_la_ventana(manager: FileSnapshotManager) -> None:
    hoy = _carpeta(manager._snapshot_dir, 0, nombre="a_borrar.txt")
    vieja = _carpeta(manager._snapshot_dir, 3, nombre="a_borrar.txt")

    resultado = await manager.cleanup_by_pattern("*a_borrar.txt")

    assert (hoy / "a_borrar.txt").is_file(), "el patrón borró material dentro de la ventana"
    assert not (vieja / "a_borrar.txt").exists()
    assert resultado.deleted_count == 1


# ---------------------------------------------------------------------------
# Borde de la ventana (cruce de medianoche UTC)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ahora", "fecha", "protegida"),
    [
        # A las 05:00 UTC, una TX iniciada hace < 6 h pudo crear su carpeta ayer.
        (datetime(2026, 12, 4, 5, 0, tzinfo=UTC), "2026-12-03", True),
        # A las 07:00 UTC ya no: cualquier TX viva empezó hoy.
        (datetime(2026, 12, 4, 7, 0, tzinfo=UTC), "2026-12-03", False),
        (datetime(2026, 12, 4, 7, 0, tzinfo=UTC), "2026-12-04", True),
        (datetime(2026, 12, 4, 5, 0, tzinfo=UTC), "2026-12-02", False),
    ],
)
def test_borde_de_la_ventana(ahora: datetime, fecha: str, protegida: bool) -> None:
    dia = datetime.strptime(fecha, "%Y-%m-%d").replace(tzinfo=UTC)
    assert modulo.en_ventana_de_tx(dia, ahora=ahora) is protegida


def test_la_ventana_usa_el_mismo_umbral_que_el_sweep() -> None:
    """Una sola fuente de verdad: si cambia el umbral del journal, cambia la ventana."""
    ahora = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    limite = (ahora - timedelta(hours=UMBRAL_PENDING_HUERFANA_HORAS)).replace(hour=0, minute=0)
    assert modulo.en_ventana_de_tx(limite, ahora=ahora)
    assert not modulo.en_ventana_de_tx(limite - timedelta(days=1), ahora=ahora)


# ---------------------------------------------------------------------------
# Ancla: todo método que borra consulta la ventana (enumera, no muestrea)
# ---------------------------------------------------------------------------

_BORRADORES = {"rmtree_link_aware", "unlink", "rmtree", "remove", "rmdir"}


def _metodos_que_borran() -> dict[str, bool]:
    arbol = ast.parse(pathlib.Path(modulo.__file__).read_text(encoding="utf-8"))
    clase = next(n for n in arbol.body if isinstance(n, ast.ClassDef) and n.name == "FileSnapshotManager")
    resultado: dict[str, bool] = {}
    for metodo in clase.body:
        if not isinstance(metodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nombres = {
            n.attr if isinstance(n, ast.Attribute) else n.id
            for n in ast.walk(metodo)
            if isinstance(n, (ast.Attribute, ast.Name))
        }
        if nombres & _BORRADORES:
            resultado[metodo.name] = bool(nombres & {"en_ventana_de_tx", "_en_carpeta_protegida"})
    return resultado


def test_todo_metodo_que_borra_consulta_la_ventana() -> None:
    """Un método nuevo que borre rompe esta igualdad hasta que se decide su receta.

    ``restore_snapshot`` borra sólo su propio backup temporal del destino, no
    material de snapshots: es la única excepción, y está congelada acá.
    """
    assert _metodos_que_borran() == {
        "cleanup_old_snapshots": True,
        "cleanup_by_pattern": True,
        "_enforce_size_limit": True,
        "restore_snapshot": False,
    }
