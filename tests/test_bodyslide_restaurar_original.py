"""Salida del journal de BodySlide trabado por un cambio ajeno (``restore-original``).

Con ``Config.xml``, ``BodySlide.xml`` o ``BuildSelection.xml`` en un contenido que la corrida no escribió, el
reconciliador no pisa nada (``CONCURRENT_MODIFICATION``) y lo repite en cada arranque: ninguna acción cerraba
ese journal y BodySlide quedaba sin poder construir. Decisión del propietario (2026-12-24): volver a los
originales guardando antes una copia de lo actual.

Propiedad: *un contenido ajeno solo se vuelve restaurable después de que su copia quedó en disco, y con las
mismas pruebas que exige el reconciliador*. Y su consecuencia para el usuario: *lo que Sky-Claw dice que hay
que hacer con un journal pendiente lo cierra de verdad* (ancla enumerada sobre todos los estados).
"""

from __future__ import annotations

import dataclasses
import logging
import pathlib
import re
import shlex
import subprocess
import sys
from typing import Any

import psutil
import pytest

from sky_claw.__main__ import _parse_args
from sky_claw.app.security.sanitize import sanitize_for_prompt
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness
from sky_claw.local.mo2.vfs_quarantine import _lanzador
from sky_claw.local.tools import bodyslide_journal as bj
from sky_claw.local.tools import bodyslide_operador as bo
from sky_claw.local.tools import bodyslide_procesos as bp
from sky_claw.local.tools.bodyslide_journal import (
    AlmacenDeJournal,
    EstadoDelJournal,
    IdentidadDeEjecucion,
    IdentidadDeProceso,
    SalidaDelPendiente,
    Veredicto,
)
from sky_claw.local.tools.bodyslide_operador import AccionDelOperador, AccionDelOperadorRechazadaError

ORIGINAL = b"<Config><TargetGame>4</TargetGame></Config>"
SEMBRADO = b"<Config><TargetGame>4</TargetGame><OutputDataPath>C:/corrida/salida/</OutputDataPath></Config>"
AJENO = b"<Config><TargetGame>4</TargetGame><OutputDataPath>C:/corrida/salida/</OutputDataPath><Mio/></Config>"
APP_ORIGINAL = b"<BodySlideConfig><SelectedPreset>Viejo</SelectedPreset></BodySlideConfig>"
APP_AJENA = b"<BodySlideConfig><SelectedPreset>Mio</SelectedPreset></BodySlideConfig>"
MAQUINA = "maquina-de-prueba"
EVIDENCIA = "BodySlide cerrado; quiero volver a la configuración de antes"
_E = EstadoDelJournal


@pytest.fixture
def exe_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    directorio = tmp_path / "BodySlide"
    directorio.mkdir()
    (directorio / "Config.xml").write_bytes(ORIGINAL)
    (directorio / "BodySlide.xml").write_bytes(APP_ORIGINAL)
    return directorio


@pytest.fixture
def almacen(tmp_path: pathlib.Path) -> AlmacenDeJournal:
    return AlmacenDeJournal(tmp_path / "state" / "bodyslide_journal", endurecer=lambda _ruta: None)


@pytest.fixture(scope="module")
def duenio_muerto() -> IdentidadDeProceso:
    proceso = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"])  # noqa: S603 - argv fijo
    creado = psutil.Process(proceso.pid).create_time()
    proceso.wait(timeout=30)
    return IdentidadDeProceso(pid=proceso.pid, creado=creado)


@pytest.fixture(autouse=True)
def _maquina_fija(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bj, "identidad_de_maquina", lambda: MAQUINA)


def _identidad(exe_dir: pathlib.Path, maquina: str = MAQUINA) -> IdentidadDeEjecucion:
    return IdentidadDeEjecucion(maquina=maquina, instancia=bj.identidad_de_instancia(exe_dir))


def _pendiente(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio: IdentidadDeProceso | None,
    estado: EstadoDelJournal = _E.TERMINAL,
) -> pathlib.Path:
    """Un journal que quedó en *estado*, con la config como la deja una corrida hasta ahí."""
    tx = bj.iniciar_transaccion(
        almacen=almacen, identidad=_identidad(exe_dir), exe_dir=exe_dir, bytes_sembrados=SEMBRADO, duenio=duenio
    )
    if estado is not _E.PREPARADO:
        tx.sembrar()
    if estado in {_E.LANZADO, _E.TERMINAL}:
        tx.marcar_lanzado()
    if estado is _E.TERMINAL:
        tx.marcar_terminal()
    documento = almacen.leer(tx.ruta)
    if documento.estado is not estado:  # los estados a los que solo se llega por un fallo
        bj._escribir_documento(tx.ruta, dataclasses.replace(documento, estado=estado), exclusivo=False)
    if estado is _E.RESTAURADO:
        (exe_dir / "Config.xml").write_bytes(ORIGINAL)
    return tx.ruta


def _recuperar(almacen: AlmacenDeJournal, exe_dir: pathlib.Path, ruta: pathlib.Path) -> bj.InformeDeRecuperacion:
    """Lo que hace el arranque de Sky-Claw con este journal."""
    return bj.recuperar_journal(ruta, almacen=almacen, identidad_actual=_identidad(exe_dir), exe_dir=exe_dir)


def _accion(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    accion: AccionDelOperador = AccionDelOperador.RESTORE_ORIGINAL,
) -> bo.InformeDelOperador:
    return bo.ejecutar_accion_del_operador(accion, almacen=almacen, exe_dir=exe_dir, evidencia=EVIDENCIA)


def _foto(raiz: pathlib.Path) -> dict[str, bytes]:
    return {p.relative_to(raiz).as_posix(): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


def _copias(almacen: AlmacenDeJournal) -> list[pathlib.Path]:
    raiz = almacen.directorio_de_copias
    return sorted(raiz.iterdir()) if raiz.exists() else []


# ---------------------------------------------------------------------------
# El camino feliz: el bloqueo existe, la acción guarda la copia y el arranque restaura
# ---------------------------------------------------------------------------


def test_restore_original_destraba_y_deja_una_copia(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    # Arrange: el bloqueo permanente, dos arranques seguidos.
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    for _ in range(2):
        assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.CONCURRENT_MODIFICATION

    # Act
    informe = _accion(almacen, exe_dir)

    # Assert: la acción no toca la config; la copia existe y el mensaje dice dónde.
    assert informe.cambio is True
    assert (exe_dir / "Config.xml").read_bytes() == AJENO
    (copia,) = _copias(almacen)
    assert (copia / "Config.xml").read_bytes() == AJENO
    assert str(copia) in informe.detalle
    # El arranque restaura con sus propias pruebas, cierra el journal y la copia queda.
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.RESTAURADO
    assert (exe_dir / "Config.xml").read_bytes() == ORIGINAL
    assert not ruta.exists()
    assert (copia / "Config.xml").read_bytes() == AJENO
    _pendiente(almacen, exe_dir, duenio_muerto, _E.PREPARADO)  # se puede volver a construir


def test_la_copia_incluye_todo_lo_que_se_va_a_reescribir_y_nada_mas(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    """``Config.xml`` sigue siendo la siembra (nuestro) y también cambia: va en la copia. Lo intacto no."""
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "BuildSelection.xml").write_bytes(b"<BuildSelection/>")  # no existía: restaurar lo borra

    _accion(almacen, exe_dir)

    (copia,) = _copias(almacen)
    assert _foto(copia) == {"BuildSelection.xml": b"<BuildSelection/>", "Config.xml": SEMBRADO}
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.RESTAURADO
    assert not (exe_dir / "BuildSelection.xml").exists()


def test_un_archivo_borrado_por_el_usuario_tambien_se_destraba(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").unlink()
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.CONCURRENT_MODIFICATION

    informe = _accion(almacen, exe_dir)

    assert informe.cambio is True
    assert _copias(almacen) == [], "no había nada que copiar"
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.RESTAURADO
    assert (exe_dir / "Config.xml").read_bytes() == ORIGINAL


def test_un_cambio_posterior_a_la_copia_tampoco_se_pisa(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    """La autorización vale para los bytes copiados, no para el archivo: BodySlide abierto en el medio no pierde nada."""
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    _accion(almacen, exe_dir)
    otro = AJENO.replace(b"<Mio/>", b"<MioDeNuevo/>")
    (exe_dir / "Config.xml").write_bytes(otro)

    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.CONCURRENT_MODIFICATION
    assert (exe_dir / "Config.xml").read_bytes() == otro

    # Repetir la acción copia también ese contenido, en otra carpeta, y destraba.
    _accion(almacen, exe_dir)
    assert sorted((c / "Config.xml").read_bytes() for c in _copias(almacen)) == sorted([AJENO, otro])
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.RESTAURADO


def test_repetir_la_accion_muchas_veces_no_corrompe_el_journal(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    """El schema admite pocos contenidos esperados: el tope descarta los viejos, nunca el actual."""
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    for vuelta in range(bj._MAX_ESPERADOS + 3):
        (exe_dir / "Config.xml").write_bytes(AJENO + b"\n" * vuelta)
        assert _accion(almacen, exe_dir).cambio is True
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.RESTAURADO


def test_queda_en_el_log_como_critical(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    with caplog.at_level(logging.CRITICAL):
        _accion(almacen, exe_dir)
    (copia,) = _copias(almacen)
    assert any(EVIDENCIA in r.getMessage() and str(copia) in r.getMessage() for r in caplog.records)


def test_sin_cambios_ajenos_no_hace_falta_y_no_escribe(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    _pendiente(almacen, exe_dir, duenio_muerto)
    antes = _foto(almacen.directorio)

    informe = _accion(almacen, exe_dir)

    assert informe.cambio is False
    assert "abrí Sky-Claw" in informe.detalle
    assert _foto(almacen.directorio) == antes


# ---------------------------------------------------------------------------
# Las pruebas que no se saltean: sin cualquiera de ellas no se escribe NADA
# ---------------------------------------------------------------------------


def _rechazada(almacen: AlmacenDeJournal, exe_dir: pathlib.Path, motivo: str) -> None:
    """La acción se rechaza por *motivo* y no cambia ni el journal, ni la config, ni deja copias."""
    antes = (_foto(almacen.directorio), _foto(exe_dir))
    with pytest.raises(AccionDelOperadorRechazadaError, match=motivo):
        _accion(almacen, exe_dir)
    assert (_foto(almacen.directorio), _foto(exe_dir)) == antes


def test_lanzado_pide_confirmar_la_terminalidad_primero(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    _pendiente(almacen, exe_dir, duenio_muerto, _E.LANZADO)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    _rechazada(almacen, exe_dir, "confirm-terminal")


def test_con_el_duenio_vivo_se_rechaza(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    _pendiente(almacen, exe_dir, None)  # el dueño es este proceso
    (exe_dir / "Config.xml").write_bytes(AJENO)
    _rechazada(almacen, exe_dir, "vivo.*Cerrá Sky-Claw")


def test_con_el_duenio_indeterminado_se_rechaza(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    antes = _foto(almacen.directorio)
    with pytest.raises(bj.RestauracionNoAutorizableError):
        bj.autorizar_restauracion_por_operador(
            ruta,
            almacen=almacen,
            identidad_actual=_identidad(exe_dir),
            exe_dir=exe_dir,
            evidencia=EVIDENCIA,
            vivacidad=lambda _pid, _creado: OwnerLiveness.INDETERMINATE,
        )
    assert _foto(almacen.directorio) == antes


@pytest.mark.parametrize("maquina", ["otra-maquina", None])
def test_otra_maquina_o_desconocida_se_rechaza(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,
    monkeypatch: pytest.MonkeyPatch,
    maquina: str | None,
) -> None:
    _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    monkeypatch.setattr(bj, "identidad_de_maquina", lambda: maquina)
    _rechazada(almacen, exe_dir, "máquina")


def test_otra_carpeta_fisica_se_rechaza(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    """El journal dice otra carpeta física aunque la instancia coincida: no se adopta nada de esta."""
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    documento = almacen.leer(ruta)
    movido = dataclasses.replace(documento, directorio_indice=documento.directorio_indice + 1)
    bj._escribir_documento(ruta, movido, exclusivo=False)
    _rechazada(almacen, exe_dir, "misma carpeta física")


def test_en_cuarentena_se_rechaza(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    bj.poner_en_cuarentena(almacen, run_id="a" * 32, motivo="siembra colgada")
    _rechazada(almacen, exe_dir, "release-quarantine")


def test_journal_corrupto_se_rechaza(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    almacen.asegurar_directorio()
    almacen.ruta_de(bj.identidad_de_instancia(exe_dir)).write_bytes(b"basura")
    _rechazada(almacen, exe_dir, "corrupto")


def test_sin_journal_lo_dice(almacen: AlmacenDeJournal, exe_dir: pathlib.Path) -> None:
    _rechazada(almacen, exe_dir, "no hay journal")


def test_una_config_enlazada_se_rechaza_con_la_salida(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No se copia ni se escribe a través de un enlace. Se simula: crear uno exige privilegio en Windows."""
    _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    real = bj._tipo_de_enlace
    monkeypatch.setattr(bj, "_tipo_de_enlace", lambda ruta: "symlink" if ruta == exe_dir / "Config.xml" else real(ruta))
    _rechazada(almacen, exe_dir, "enlace.*archivo normal")


@pytest.mark.parametrize(
    ("vivos", "motivo"),
    [
        ([{"pid": 7, "name": "BodySlide x64.exe", "exe": None}], r"BodySlide x64\.exe"),
        ([{"pid": 8, "name": "OutfitStudio.exe", "exe": None}], r"OutfitStudio\.exe"),
        (OSError("sin permiso"), "comprobar"),
    ],
)
def test_con_bodyslide_abierto_o_sin_poder_mirar_se_rechaza(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,
    monkeypatch: pytest.MonkeyPatch,
    vivos: Any,
    motivo: str,
) -> None:
    """BodySlide reescribe su config al cerrarse: con uno abierto la copia no sería lo último del usuario."""

    def _vivos() -> Any:
        if isinstance(vivos, BaseException):
            raise vivos
        return vivos

    monkeypatch.setattr(bp, "_procesos_vivos", _vivos)
    _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    _rechazada(almacen, exe_dir, motivo)


def test_si_la_copia_falla_el_contenido_ajeno_no_se_vuelve_restaurable(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    journal = ruta.read_bytes()
    real = bj._escribir_y_sincronizar

    def _disco_lleno(destino: pathlib.Path, blob: bytes) -> None:
        if almacen.directorio_de_copias in destino.parents:
            raise OSError(28, "No space left on device")
        real(destino, blob)

    monkeypatch.setattr(bj, "_escribir_y_sincronizar", _disco_lleno)
    with pytest.raises(AccionDelOperadorRechazadaError):
        _accion(almacen, exe_dir)
    assert ruta.read_bytes() == journal
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.CONCURRENT_MODIFICATION
    assert (exe_dir / "Config.xml").read_bytes() == AJENO


def test_una_copia_que_no_se_relee_igual_no_autoriza(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    journal = ruta.read_bytes()
    real = bj._escribir_y_sincronizar
    monkeypatch.setattr(
        bj,
        "_escribir_y_sincronizar",
        lambda destino, blob: real(destino, blob[:-1] if almacen.directorio_de_copias in destino.parents else blob),
    )
    with pytest.raises(AccionDelOperadorRechazadaError, match="copia"):
        _accion(almacen, exe_dir)
    assert ruta.read_bytes() == journal


# ---------------------------------------------------------------------------
# Lo que Sky-Claw dice que hay que hacer cierra el journal (todos los estados)
# ---------------------------------------------------------------------------

_ALTERACIONES: dict[str, tuple[str, bytes | None] | None] = {
    "nada": None,
    "config_ajena": ("Config.xml", AJENO),
    "config_borrada": ("Config.xml", None),
    "app_ajena": ("BodySlide.xml", APP_AJENA),
    "seleccion_ajena": ("BuildSelection.xml", b"<BuildSelection/>"),
}
#: Las salidas que son una acción del operador, y cuál.
_ACCION_DE: dict[SalidaDelPendiente, AccionDelOperador] = {
    SalidaDelPendiente.LIBERAR_CUARENTENA: AccionDelOperador.RELEASE_QUARANTINE,
    SalidaDelPendiente.CONFIRMAR_TERMINALIDAD: AccionDelOperador.CONFIRM_TERMINAL,
    SalidaDelPendiente.RESTAURAR_ORIGINAL: AccionDelOperador.RESTORE_ORIGINAL,
}


def test_las_salidas_estan_congeladas_y_todas_tienen_texto() -> None:
    assert {s.value for s in SalidaDelPendiente} == {
        "REABRIR",
        "LIBERAR_CUARENTENA",
        "CONFIRMAR_TERMINALIDAD",
        "RESTAURAR_ORIGINAL",
        "QUITAR_ENLACE",
        "APARTAR_ARCHIVO",
        "PEDIR_AYUDA",
        # Del journal de publicación (``publicacion_de_mod.diagnosticar``): tests/test_publicacion_rescate.py
        "REABRIR_PUBLICACION",
        "ABRIR_OTRO_MO2",
        "QUITAR_ENLACE_DEL_MOD",
        "DEVOLVER_EL_MOD",
    }
    assert set(bj.QUE_HACER) == set(SalidaDelPendiente)


def test_toda_accion_que_escribe_es_la_salida_de_algun_pendiente_y_su_texto_la_nombra() -> None:
    """Una acción nueva sin salida que la recomiende, o un texto que no la nombre, rompe esto."""
    assert set(_ACCION_DE.values()) == set(AccionDelOperador) - {AccionDelOperador.STATUS}
    for salida, accion in _ACCION_DE.items():
        assert f"--mode bodyslide-recovery --bodyslide-recovery-action {accion.value}" in bj.QUE_HACER[salida]


@pytest.mark.parametrize("cuarentena", [False, True], ids=["libre", "cuarentena"])
@pytest.mark.parametrize("alteracion", list(_ALTERACIONES))
@pytest.mark.parametrize("estado", list(EstadoDelJournal), ids=lambda e: e.value)
def test_seguir_lo_que_dice_el_diagnostico_cierra_el_journal(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,
    estado: EstadoDelJournal,
    alteracion: str,
    cuarentena: bool,
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto, estado)
    cambio = _ALTERACIONES[alteracion]
    if cambio is not None:
        nombre, contenido = cambio
        if contenido is None:
            (exe_dir / nombre).unlink()
        else:
            (exe_dir / nombre).write_bytes(contenido)
    if cuarentena:
        bj.poner_en_cuarentena(almacen, run_id="a" * 32, motivo="siembra colgada")

    seguidas: list[SalidaDelPendiente] = []
    while ruta.exists():
        assert len(seguidas) < 5, f"el diagnóstico no converge: {seguidas}"
        diagnostico = bj.diagnosticar_pendiente(ruta, almacen=almacen, maquina=MAQUINA, exe_dir=exe_dir)
        seguidas.append(diagnostico.salida)
        if diagnostico.salida is SalidaDelPendiente.REABRIR:
            _recuperar(almacen, exe_dir, ruta)
            assert not ruta.exists(), f"dijo que alcanzaba con reabrir y no: {seguidas}"
        else:
            assert _accion(almacen, exe_dir, _ACCION_DE[diagnostico.salida]).cambio is True

    if estado is not _E.RESTAURADO:  # ese ya había restaurado: lo que haya después es del usuario
        assert (exe_dir / "Config.xml").read_bytes() == ORIGINAL
        assert (exe_dir / "BodySlide.xml").read_bytes() == APP_ORIGINAL
        assert not (exe_dir / "BuildSelection.xml").exists()
    # Lo ajeno que se reescribió quedó copiado. Riesgo aceptado (2026-11-25): lo que ``confirm-terminal`` adopta
    # de BodySlide.xml y BuildSelection.xml, que son estado propio de BodySlide, no se copia.
    if cambio is not None and cambio[1] is not None and SalidaDelPendiente.RESTAURAR_ORIGINAL in seguidas:
        assert any(cambio[1] in _foto(copia).values() for copia in _copias(almacen))


def test_el_diagnostico_de_un_journal_corrupto_o_de_otra_maquina_no_promete_un_comando(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    otra = bj.diagnosticar_pendiente(ruta, almacen=almacen, maquina="otra", exe_dir=exe_dir)
    ruta.write_bytes(b"basura")
    corrupto = bj.diagnosticar_pendiente(ruta, almacen=almacen, maquina=MAQUINA, exe_dir=exe_dir)
    for diagnostico in (otra, corrupto):
        assert diagnostico.salida is SalidaDelPendiente.PEDIR_AYUDA
        assert diagnostico.detalle and diagnostico.detalle in diagnostico.que_hacer
        assert "--mode" not in diagnostico.que_hacer


def test_un_archivo_demasiado_grande_no_se_confunde_con_un_enlace(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso, tmp_path: pathlib.Path
) -> None:
    """Ya es un archivo normal: pedir que lo reemplacen por uno normal no lleva a nada. Apartarlo sí destraba."""
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    grande = exe_dir / "Config.xml"
    grande.write_bytes(b"x" * (bj.MAX_BYTES_POR_ARCHIVO + 1))

    diagnostico = bj.diagnosticar_pendiente(ruta, almacen=almacen, maquina=MAQUINA, exe_dir=exe_dir)
    assert diagnostico.salida is SalidaDelPendiente.APARTAR_ARCHIVO
    with pytest.raises(AccionDelOperadorRechazadaError) as rechazo:
        _accion(almacen, exe_dir)
    for texto in (diagnostico.que_hacer, str(rechazo.value)):
        assert "4 MB" in texto and "sin borrarlo" in texto and "enlace" not in texto
    assert _copias(almacen) == []

    grande.rename(tmp_path / "apartado.xml")
    assert _accion(almacen, exe_dir).cambio is True
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.RESTAURADO


#: Las acciones que transicionan el journal, y desde qué estado.
_TRANSICIONAN = {AccionDelOperador.CONFIRM_TERMINAL: _E.LANZADO, AccionDelOperador.RESTORE_ORIGINAL: _E.TERMINAL}


@pytest.mark.parametrize("accion", list(_TRANSICIONAN), ids=lambda a: a.value)
async def test_si_no_se_puede_releer_lo_publicado_no_dice_que_no_cambio_nada(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    accion: AccionDelOperador,
) -> None:
    """El journal ya se reemplazó y falla la relectura: la acción pudo quedar hecha y el arranque la va a aplicar."""
    from sky_claw.__main__ import _main

    ruta = _pendiente(almacen, exe_dir, duenio_muerto, _TRANSICIONAN[accion])
    (exe_dir / "Config.xml").write_bytes(AJENO)
    leer, publicar, publicado = AlmacenDeJournal.leer, bj._publicar_temporal, []

    def _publicar(temporal: pathlib.Path, destino: pathlib.Path) -> None:
        publicar(temporal, destino)
        publicado.append(destino)

    def _leer(self: AlmacenDeJournal, cual: pathlib.Path) -> bj.DocumentoDeJournal:
        if publicado:
            raise OSError("disco sin respuesta")
        return leer(self, cual)

    monkeypatch.setattr(bj, "AlmacenDeJournal", lambda: almacen)
    with monkeypatch.context() as parche, caplog.at_level(logging.INFO, logger="sky_claw"):
        parche.setattr(bj, "_publicar_temporal", _publicar)
        parche.setattr(AlmacenDeJournal, "leer", _leer)
        with pytest.raises(SystemExit) as salida:
            await _main(
                ["--mode", "bodyslide-recovery", "--bodyslide-exe", str(exe_dir / "BodySlide.exe")]
                + ["--bodyslide-recovery-action", accion.value, "--bodyslide-evidence", EVIDENCIA]
            )

    assert salida.value.code == 1
    texto = "\n".join(r.getMessage() for r in caplog.records)
    assert "no se cambió nada" not in texto
    assert "no se pudo confirmar" in texto and "disco sin respuesta" in texto
    assert all(str(copia) in texto for copia in _copias(almacen))
    assert len(_copias(almacen)) == (accion is AccionDelOperador.RESTORE_ORIGINAL)
    assert almacen.leer(ruta).estado is not _TRANSICIONAN[accion], "el journal sí había cambiado"


def test_un_fallo_antes_de_publicar_sigue_siendo_un_rechazo(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    antes = ruta.read_bytes()

    def _falla(*_args: Any) -> None:
        raise OSError("disco lleno")

    monkeypatch.setattr(bj, "_publicar_temporal", _falla)
    with pytest.raises(AccionDelOperadorRechazadaError, match="disco lleno"):
        _accion(almacen, exe_dir)
    assert ruta.read_bytes() == antes


def test_el_diagnostico_no_escribe(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    antes = (_foto(almacen.directorio), _foto(exe_dir))
    bj.diagnosticar_pendiente(ruta, almacen=almacen, maquina=MAQUINA, exe_dir=exe_dir)
    assert (_foto(almacen.directorio), _foto(exe_dir)) == antes


def test_los_textos_llegan_enteros_al_usuario() -> None:
    """El servicio sanea el mensaje antes de mostrarlo: un comando cortado o alterado no sirve."""
    for texto in bj.QUE_HACER.values():
        assert sanitize_for_prompt(texto) == texto


# ---------------------------------------------------------------------------
# status y la CLI
# ---------------------------------------------------------------------------


def test_los_comandos_que_se_muestran_corren_tal_como_estan_escritos() -> None:
    """Con el programa adelante y la evidencia puesta: copiado del mensaje, el comando pasa por el parser real."""
    vistos: dict[SalidaDelPendiente, list[tuple[str, str]]] = {}
    for salida, texto in bj.QUE_HACER.items():
        for comando in re.findall(r"`([^`]+)`", texto):
            programa = f"{_lanzador()} "
            assert comando.startswith(programa), comando
            args = _parse_args(shlex.split(comando.removeprefix(programa)))
            accion, evidencia = {
                "vfs-quarantine": (args.vfs_quarantine_action, args.vfs_evidence),
                "bodyslide-recovery": (args.bodyslide_recovery_action, args.bodyslide_evidence),
            }[args.mode]
            assert evidencia == "<qué verificaste>"
            vistos.setdefault(salida, []).append((args.mode, accion))
    assert vistos == {
        SalidaDelPendiente.LIBERAR_CUARENTENA: [("bodyslide-recovery", "release-quarantine")],
        SalidaDelPendiente.CONFIRMAR_TERMINALIDAD: [
            ("vfs-quarantine", "release"),
            ("bodyslide-recovery", "confirm-terminal"),
        ],
        SalidaDelPendiente.RESTAURAR_ORIGINAL: [("bodyslide-recovery", "restore-original")],
    }


@pytest.mark.parametrize("estado", [_E.LANZADO, _E.TERMINAL], ids=lambda e: e.value)
def test_el_comando_apunta_a_la_instalacion_elegida_y_no_a_la_configurada(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso, estado: EstadoDelJournal
) -> None:
    """Sin ``--bodyslide-exe`` el comando copiado actuaba sobre la instalación de la config (review CodeRabbit #1296)."""
    elegida = exe_dir.with_name("Body Slide B")  # con un espacio
    exe_dir.rename(elegida)
    exe = elegida / "BodySlide x64.exe"
    _pendiente(almacen, elegida, duenio_muerto, estado)
    (elegida / "Config.xml").write_bytes(AJENO)
    (visto,) = bo.ejecutar_accion_del_operador(
        AccionDelOperador.STATUS, almacen=almacen, exe_dir=elegida, evidencia=None, exe=exe
    ).journals
    comando = re.findall(r"`([^`]+)`", visto.que_hacer)[-1]
    args = _parse_args(shlex.split(comando.removeprefix(f"{_lanzador()} ")))
    assert args.bodyslide_exe == exe
    assert sanitize_for_prompt(visto.que_hacer) == visto.que_hacer


def test_restore_original_pide_cerrar_los_dos_programas_que_exige_cerrados() -> None:
    texto = bj.QUE_HACER[SalidaDelPendiente.RESTAURAR_ORIGINAL]
    assert "Cerrá Sky-Claw, BodySlide y Outfit Studio" in texto


def test_status_dice_que_hacer_con_el_journal_de_esta_instalacion(
    almacen: AlmacenDeJournal, exe_dir: pathlib.Path, duenio_muerto: IdentidadDeProceso
) -> None:
    _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    (visto,) = _accion(almacen, exe_dir, AccionDelOperador.STATUS).journals
    assert visto.que_hacer == f"{bj.QUE_HACER[SalidaDelPendiente.RESTAURAR_ORIGINAL]} Detalle: Config.xml"


async def test_restore_original_de_punta_a_punta_por_la_cli(
    almacen: AlmacenDeJournal,
    exe_dir: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from sky_claw.__main__ import _main

    monkeypatch.setattr(bj, "AlmacenDeJournal", lambda: almacen)
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    comando = ["--mode", "bodyslide-recovery", "--bodyslide-exe", str(exe_dir / "BodySlide.exe")]

    with caplog.at_level(logging.INFO, logger="sky_claw"):
        await _main(comando)
    assert "restore-original" in "\n".join(r.getMessage() for r in caplog.records), "status tiene que decir la salida"
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="sky_claw"):
        await _main([*comando, "--bodyslide-recovery-action", "restore-original", "--bodyslide-evidence", EVIDENCIA])

    (copia,) = _copias(almacen)
    assert str(copia) in "\n".join(r.getMessage() for r in caplog.records)
    assert _recuperar(almacen, exe_dir, ruta).veredicto is Veredicto.RESTAURADO
