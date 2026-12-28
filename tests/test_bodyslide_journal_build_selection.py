"""BodySlide PR 4c-1a — el journal siembra también ``BuildSelection.xml`` (brief 4c, D-N5).

Brief: ``docs/design/specs/2026-12-09-bodyslide-pr4c-brief.md``.

Propiedad que se ancla: *todo archivo que Sky-Claw siembra en ``AppDir`` entra por la MISMA
transacción del journal*: se registra su original antes de mutar nada, se escribe solo si nadie lo
cambió desde entonces y se restaura con la misma recuperación fail-closed. En el camino del operador
(``registrar_terminalidad_por_operador``) todo archivo sembrado conserva el hash de la siembra: una
edición hecha durante la espera nunca se toma por salida de la corrida.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys
from typing import Any

import psutil
import pytest

from sky_claw.local.tools import bodyslide_journal as bj
from sky_claw.local.tools.bodyslide_journal import (
    AlmacenDeJournal,
    IdentidadDeEjecucion,
    IdentidadDeProceso,
    ModificacionConcurrenteError,
    PrecondicionDelJournalError,
    Veredicto,
    identidad_de_instancia,
    iniciar_transaccion,
    recuperar_journal,
    registrar_terminalidad_por_operador,
)

ORIGINAL = b"<Config><TargetGame>4</TargetGame></Config>"
SEMBRADO = b"<Config><TargetGame>4</TargetGame><GameDataPath>C:/juego/Data</GameDataPath></Config>"
APP_ORIGINAL = b"<BodySlideConfig><SelectedPreset>Viejo</SelectedPreset></BodySlideConfig>"
SELECCION_DEL_OPERADOR = b'<BuildSelection><OutputChoice path="a\\b" choice="Viejo"/></BuildSelection>'
SELECCION_SEMBRADA = b'<BuildSelection><OutputChoice path="a\\b" choice="Nuevo"/></BuildSelection>'
SELECCION_CON_RECORDS = b'<BuildSelection><OutputChoice path="a\\b" choice="Nuevo"/><Record/></BuildSelection>'
MAQUINA = "maquina-de-prueba"
EVIDENCIA = "el operador verificó que BodySlide.exe no corre"


def _sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _sin_endurecer(_ruta: pathlib.Path) -> None:
    """Los tests de lógica no pagan ``icacls`` por directorio."""


@pytest.fixture
def exe_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    directorio = tmp_path / "BodySlide"
    directorio.mkdir()
    (directorio / "Config.xml").write_bytes(ORIGINAL)
    (directorio / "BodySlide.xml").write_bytes(APP_ORIGINAL)
    (directorio / "BuildSelection.xml").write_bytes(SELECCION_DEL_OPERADOR)
    return directorio


@pytest.fixture
def almacen(tmp_path: pathlib.Path) -> AlmacenDeJournal:
    return AlmacenDeJournal(tmp_path / "state" / "bodyslide_journal", endurecer=_sin_endurecer)


@pytest.fixture(scope="module")
def duenio_muerto() -> IdentidadDeProceso:
    proceso = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"])  # noqa: S603 - argv fijo
    creado = psutil.Process(proceso.pid).create_time()
    proceso.wait(timeout=30)
    return IdentidadDeProceso(pid=proceso.pid, creado=creado)


def _identidad(exe_dir: pathlib.Path) -> IdentidadDeEjecucion:
    return IdentidadDeEjecucion(maquina=MAQUINA, instancia=identidad_de_instancia(exe_dir))


def _iniciar(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    *,
    seleccion: bytes | None = SELECCION_SEMBRADA,
    duenio: IdentidadDeProceso | None = None,
) -> bj.TransaccionDeConfig:
    return iniciar_transaccion(
        almacen=almacen,
        identidad=_identidad(exe_dir),
        exe_dir=exe_dir,
        bytes_sembrados=SEMBRADO,
        build_selection=seleccion,
        duenio=duenio,
    )


def _recuperar(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> bj.InformeDeRecuperacion:
    return recuperar_journal(
        almacen.ruta_de(identidad_de_instancia(exe_dir)),
        almacen=almacen,
        identidad_actual=_identidad(exe_dir),
        exe_dir=exe_dir,
    )


def _esperados(ruta: pathlib.Path) -> dict[str, list[str]]:
    datos: dict[str, Any] = json.loads(ruta.read_text(encoding="utf-8"))
    return {archivo["nombre"]: archivo["esperados_sha256"] for archivo in datos["archivos"]}


# ---------------------------------------------------------------------------
# Contrato
# ---------------------------------------------------------------------------


def test_los_archivos_sembrables_estan_congelados() -> None:
    """Igualdad literal: un archivo sembrado nuevo rompe el ancla hasta que se le escribe su receta."""
    assert bj.ARCHIVOS_SEMBRABLES == ("Config.xml", "BuildSelection.xml")
    assert set(bj.ARCHIVOS_SEMBRABLES) <= set(bj.ARCHIVOS_JOURNALEADOS)


# ---------------------------------------------------------------------------
# PREPARADO y siembra
# ---------------------------------------------------------------------------


def test_preparado_registra_la_siembra_de_build_selection_sin_mutar(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path
) -> None:
    # Act
    tx = _iniciar(almacen, exe_dir)
    # Assert: el journal conoce las dos siembras y el disco no cambió.
    esperados = _esperados(tx.ruta)
    assert esperados["Config.xml"] == [_sha(SEMBRADO)]
    assert esperados["BuildSelection.xml"] == [_sha(SELECCION_SEMBRADA)]
    assert (exe_dir / "BuildSelection.xml").read_bytes() == SELECCION_DEL_OPERADOR


def test_sin_build_selection_la_conducta_no_cambia(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    tx = _iniciar(almacen, exe_dir, seleccion=None)
    tx.sembrar()
    assert _esperados(tx.ruta)["BuildSelection.xml"] == []
    assert (exe_dir / "BuildSelection.xml").read_bytes() == SELECCION_DEL_OPERADOR


def test_sembrar_escribe_los_dos_archivos(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    tx = _iniciar(almacen, exe_dir)
    tx.sembrar()
    assert (exe_dir / "Config.xml").read_bytes() == SEMBRADO
    assert (exe_dir / "BuildSelection.xml").read_bytes() == SELECCION_SEMBRADA
    assert tx.estado is bj.EstadoDelJournal.SEMBRADO


def test_build_selection_alterado_no_escribe_ninguno(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    """Se verifican TODOS los originales antes de escribir el primero: no hay siembras a medias."""
    tx = _iniciar(almacen, exe_dir)
    alterado = b"<BuildSelection><Operador/></BuildSelection>"
    (exe_dir / "BuildSelection.xml").write_bytes(alterado)
    with pytest.raises(ModificacionConcurrenteError):
        tx.sembrar()
    assert (exe_dir / "Config.xml").read_bytes() == ORIGINAL
    assert (exe_dir / "BuildSelection.xml").read_bytes() == alterado


def test_build_selection_demasiado_grande_no_se_inicia(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    with pytest.raises(PrecondicionDelJournalError):
        _iniciar(almacen, exe_dir, seleccion=b"x" * (bj.MAX_BYTES_POR_ARCHIVO + 1))
    assert not almacen.ruta_de(identidad_de_instancia(exe_dir)).exists()


# ---------------------------------------------------------------------------
# Recuperación
# ---------------------------------------------------------------------------


def test_recuperar_restaura_la_seleccion_del_operador(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    tx = _iniciar(almacen, exe_dir, duenio=duenio_muerto)
    tx.sembrar()
    informe = _recuperar(almacen, exe_dir)
    assert informe.veredicto is Veredicto.RESTAURADO
    assert set(informe.restaurados) == {"Config.xml", "BuildSelection.xml"}
    assert (exe_dir / "BuildSelection.xml").read_bytes() == SELECCION_DEL_OPERADOR
    assert (exe_dir / "Config.xml").read_bytes() == ORIGINAL


def test_sin_seleccion_previa_la_sembrada_se_retira(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    (exe_dir / "BuildSelection.xml").unlink()
    tx = _iniciar(almacen, exe_dir, duenio=duenio_muerto)
    tx.sembrar()
    informe = _recuperar(almacen, exe_dir)
    assert informe.veredicto is Veredicto.RESTAURADO
    assert not (exe_dir / "BuildSelection.xml").exists()


def test_el_runner_al_terminar_adopta_los_records_de_bodyslide(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    """Camino del runner: el proceso terminó, lo observado es de la corrida y se restaura el original."""
    tx = _iniciar(almacen, exe_dir, duenio=duenio_muerto)
    tx.sembrar()
    tx.marcar_lanzado()
    (exe_dir / "BuildSelection.xml").write_bytes(SELECCION_CON_RECORDS)
    tx.marcar_terminal()
    informe = _recuperar(almacen, exe_dir)
    assert informe.veredicto is Veredicto.RESTAURADO
    assert (exe_dir / "BuildSelection.xml").read_bytes() == SELECCION_DEL_OPERADOR


# ---------------------------------------------------------------------------
# Camino del operador (review Codex #1147): la siembra de BuildSelection se conserva
# ---------------------------------------------------------------------------


def _registrar(tx: bj.TransaccionDeConfig, almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    registrar_terminalidad_por_operador(
        tx.ruta,
        almacen=almacen,
        identidad_actual=_identidad(exe_dir),
        exe_dir=exe_dir,
        evidencia=EVIDENCIA,
        exigir_terminada=lambda: None,
    )


def test_el_operador_conserva_el_hash_de_la_seleccion_sembrada(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    tx = _iniciar(almacen, exe_dir, duenio=duenio_muerto)
    tx.sembrar()
    tx.marcar_lanzado()
    _registrar(tx, almacen, exe_dir)
    assert _esperados(tx.ruta)["BuildSelection.xml"] == [_sha(SELECCION_SEMBRADA)]


def test_una_edicion_de_la_seleccion_durante_la_espera_no_se_pisa(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    # Arrange: cuelgue; durante la espera alguien edita BuildSelection.xml.
    tx = _iniciar(almacen, exe_dir, duenio=duenio_muerto)
    tx.sembrar()
    tx.marcar_lanzado()
    editada = b"<BuildSelection><Edicion/></BuildSelection>"
    (exe_dir / "BuildSelection.xml").write_bytes(editada)
    # Act
    _registrar(tx, almacen, exe_dir)
    informe = _recuperar(almacen, exe_dir)
    # Assert: no se escribe ningún archivo y el journal queda para el operador.
    assert informe.veredicto is Veredicto.CONCURRENT_MODIFICATION
    assert (exe_dir / "BuildSelection.xml").read_bytes() == editada
    assert (exe_dir / "Config.xml").read_bytes() == SEMBRADO
    assert tx.ruta.exists()


def test_sin_siembra_de_seleccion_el_operador_sigue_adoptando_lo_observado(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    """BuildSelection.xml no sembrado sigue siendo estado propio de BodySlide (decisión 2026-11-25)."""
    tx = _iniciar(almacen, exe_dir, seleccion=None, duenio=duenio_muerto)
    tx.sembrar()
    tx.marcar_lanzado()
    (exe_dir / "BuildSelection.xml").write_bytes(SELECCION_CON_RECORDS)
    _registrar(tx, almacen, exe_dir)
    assert _esperados(tx.ruta)["BuildSelection.xml"] == [_sha(SELECCION_CON_RECORDS)]


def test_una_siembra_identica_al_original_tambien_detecta_la_edicion_en_la_espera(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    """Review Codex #1151: sin la huella sembrada, el operador adoptaba la edición y la recuperación la pisaba."""
    # Arrange: la selección sembrada coincide byte por byte con la del operador.
    tx = _iniciar(almacen, exe_dir, seleccion=SELECCION_DEL_OPERADOR, duenio=duenio_muerto)
    tx.sembrar()
    tx.marcar_lanzado()
    editada = b"<BuildSelection><Edicion/></BuildSelection>"
    (exe_dir / "BuildSelection.xml").write_bytes(editada)
    # Act
    _registrar(tx, almacen, exe_dir)
    informe = _recuperar(almacen, exe_dir)
    # Assert
    assert informe.veredicto is Veredicto.CONCURRENT_MODIFICATION
    assert (exe_dir / "BuildSelection.xml").read_bytes() == editada
