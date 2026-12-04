"""D-01: con el journal compartido, «la última operación del agente» no cruza instalaciones.

Desde D-01 todas las instalaciones del mismo usuario comparten ``journal.db``
y los servicios escriben con ``agent_id`` constantes. La propiedad del
mecanismo: *una selección por agente sólo es segura si está acotada a la raíz
de la instalación*. Hoy hay un solo consumidor productivo de esa selección (el
guard Stage 5→8 de grass) y lo acota; el deshacer por agente
(``undo_last_operation`` / ``execute_rollback``) no tiene consumidor productivo, y
un censo AST lo congela así hasta que se decida su acotamiento.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.app.db.journal import OperationJournal, OperationStatus, OperationType

_RAIZ_REPO = pathlib.Path(__file__).resolve().parents[1]
_AGENTE = "loot-sorting-service"


@pytest.fixture
async def journal(tmp_path: pathlib.Path):
    j = OperationJournal(tmp_path / "journal.db")
    await j.open()
    yield j
    await j.close()


async def _operacion(journal: OperationJournal, destino: pathlib.Path, metadata: dict | None = None) -> int:
    tx = await journal.begin_transaction("op", agent_id=_AGENTE)
    entrada = await journal.begin_operation(
        agent_id=_AGENTE,
        operation_type=OperationType.FILE_MODIFY,
        target_path=str(destino),
        transaction_id=tx,
        metadata=metadata,
    )
    await journal.complete_operation(entrada)
    return entrada


async def test_la_ultima_operacion_acotada_no_devuelve_la_de_otra_instalacion(
    journal: OperationJournal, tmp_path: pathlib.Path
) -> None:
    perfil_a = tmp_path / "instalacion_a" / "profiles" / "Default"
    perfil_b = tmp_path / "instalacion_b" / "profiles" / "Default"
    propia = await _operacion(journal, perfil_a / "loadorder.txt")
    await _operacion(journal, perfil_b / "loadorder.txt")  # la más nueva es de B

    sin_acotar = await journal.get_last_operation(_AGENTE, [OperationStatus.COMPLETED])
    acotada = await journal.get_last_operation(_AGENTE, [OperationStatus.COMPLETED], bajo_raiz=perfil_a)

    assert sin_acotar is not None and sin_acotar.id != propia, "control: sin acotar se ve la de B"
    assert acotada is not None and acotada.id == propia


async def test_sin_operacion_propia_devuelve_none(journal: OperationJournal, tmp_path: pathlib.Path) -> None:
    await _operacion(journal, tmp_path / "otra" / "profiles" / "Default" / "plugins.txt")

    assert (
        await journal.get_last_operation(
            _AGENTE, [OperationStatus.COMPLETED], bajo_raiz=tmp_path / "mia" / "profiles" / "Default"
        )
        is None
    )


async def test_un_prefijo_de_nombre_no_cuenta_como_la_misma_raiz(
    journal: OperationJournal, tmp_path: pathlib.Path
) -> None:
    """``Default2`` no está bajo ``Default``: la comparación es por componentes, no por texto."""
    await _operacion(journal, tmp_path / "profiles" / "Default2" / "loadorder.txt")

    assert (
        await journal.get_last_operation(
            _AGENTE, [OperationStatus.COMPLETED], bajo_raiz=tmp_path / "profiles" / "Default"
        )
        is None
    )


async def test_cuenta_cualquier_archivo_tocado_registrado_en_metadata(
    journal: OperationJournal, tmp_path: pathlib.Path
) -> None:
    """El informe de vuelo guarda en ``target_path`` sólo el primer archivo; el resto viaja en metadata."""
    perfil = tmp_path / "profiles" / "Default"
    propia = await _operacion(
        journal,
        tmp_path / "AppData" / "plugins.txt",
        metadata={"files_touched": [str(tmp_path / "AppData" / "plugins.txt"), str(perfil / "loadorder.txt")]},
    )

    acotada = await journal.get_last_operation(_AGENTE, [OperationStatus.COMPLETED], bajo_raiz=perfil)

    assert acotada is not None and acotada.id == propia


# ---------------------------------------------------------------------------
# Censo: quién selecciona «la última operación del agente»
# ---------------------------------------------------------------------------


def _llamadas(nombre: str) -> dict[str, list[ast.Call]]:
    halladas: dict[str, list[ast.Call]] = {}
    for archivo in sorted((_RAIZ_REPO / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) and nodo.func.attr == nombre:
                halladas.setdefault(archivo.relative_to(_RAIZ_REPO).as_posix(), []).append(nodo)
    return halladas


def test_toda_seleccion_productiva_por_agente_esta_acotada_a_la_instalacion() -> None:
    """Cada llamada a ``get_last_operation`` pasa ``bajo_raiz``, salvo la de ``undo_last_operation``.

    Esa excepción vale sólo mientras el deshacer por agente no tenga consumidor
    productivo (ver el test siguiente).
    """
    sin_acotar = {
        ruta: len([c for c in llamadas if not any(k.arg == "bajo_raiz" for k in c.keywords)])
        for ruta, llamadas in _llamadas("get_last_operation").items()
    }
    assert {ruta: n for ruta, n in sin_acotar.items() if n} == {"sky_claw/app/db/rollback_manager.py": 1}


def test_el_deshacer_por_agente_no_tiene_consumidor_productivo() -> None:
    """Un llamador nuevo de ``execute_rollback`` o ``undo_last_operation`` rompe esta igualdad.

    Con el journal compartido, deshacer «la última del agente» puede restaurar
    la operación de otra instalación. Antes de cablear un llamador hay que acotar
    la selección (``bajo_raiz``) y escribir su test.
    """
    assert {r: len(c) for r, c in _llamadas("undo_last_operation").items()} == {
        "sky_claw/app/orchestrator/supervisor.py": 1
    }
    assert _llamadas("execute_rollback") == {}


async def test_una_ruta_relativa_no_cuenta_aunque_el_cwd_caiga_bajo_la_raiz(
    journal: OperationJournal, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail-closed: una ruta relativa no se resuelve contra el cwd de quien consulta."""
    perfil = tmp_path / "profiles" / "Default"
    perfil.mkdir(parents=True)
    monkeypatch.chdir(perfil)
    await _operacion(journal, pathlib.Path("loadorder.txt"))

    assert await journal.get_last_operation(_AGENTE, [OperationStatus.COMPLETED], bajo_raiz=perfil) is None


async def test_metadata_legacy_no_objeto_no_rompe_el_recorrido(
    journal: OperationJournal, tmp_path: pathlib.Path
) -> None:
    """Una fila ajena con metadata JSON-lista se saltea; la propia, más vieja, se encuentra igual."""
    perfil = tmp_path / "mia" / "profiles" / "Default"
    propia = await _operacion(journal, perfil / "loadorder.txt")
    ajena = await _operacion(journal, tmp_path / "otra" / "profiles" / "Default" / "loadorder.txt")
    db = journal._db
    assert db is not None
    await db.execute("UPDATE journal_entries SET metadata = ? WHERE id = ?", ('["legacy"]', ajena))
    await db.commit()

    acotada = await journal.get_last_operation(_AGENTE, [OperationStatus.COMPLETED], bajo_raiz=perfil)

    assert acotada is not None and acotada.id == propia
