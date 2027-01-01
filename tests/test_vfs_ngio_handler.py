"""El worker abre Skyrim con SKSE y acredita su identidad y su salida: el recorrido del handler de NGIO.

El reconocimiento por handle tiene sus propias pruebas (``test_vfs_proceso_del_job*.py``); acá se fija qué hace el
handler con lo que el vigía le contesta: qué publica, qué lo corta sin esperar y que nada quede abierto al cancelar.
"""

from __future__ import annotations

import asyncio
import pathlib
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from sky_claw.local.mo2 import vfs_worker
from sky_claw.local.mo2.vfs_contracts import VfsJob, VfsToolExitEvent, VfsToolStartedEvent
from sky_claw.local.mo2.vfs_job_identity import PruebaDeJob
from sky_claw.local.mo2.vfs_proceso_del_job import AtribucionDeProcesoError, FotoDelJob

PRUEBA = PruebaDeJob(nombre="Local\\SkyClawVfs-" + "cd" * 16, pid=1, procesos_totales=1, procesos_activos=1)
_SIN_JUEGO = FotoDelJob(encontrado=False)
_CON_JUEGO = FotoDelJob(encontrado=True)
_ILEGIBLE = FotoDelJob(encontrado=False, motivo="no se pudo leer al miembro 7 del Job: ACCESS_DENIED")


class _Vigia:
    """Contesta las fotos y las salidas de un guion; después de la última repite la última."""

    pid = 4321
    create_time = 1700000000.25

    def __init__(self, fotos: list[FotoDelJob | Exception], salidas: list[int | None], linea: list[str]) -> None:
        self.fotos = fotos
        self.salidas = salidas
        self.linea = linea
        self.en_uso = 0
        self.cerrado = 0
        self.bloqueo: threading.Event | None = None
        self.esperando = threading.Event()

    def buscar(self) -> FotoDelJob:
        self.linea.append("foto")
        foto = self.fotos.pop(0) if len(self.fotos) > 1 else self.fotos[0]
        if isinstance(foto, Exception):
            raise foto
        return foto

    def esperar_salida(self, _segundos: float) -> int | None:
        self.en_uso += 1
        try:
            if self.bloqueo is not None:
                self.esperando.set()
                assert self.bloqueo.wait(timeout=10)
            return self.salidas.pop(0) if len(self.salidas) > 1 else self.salidas[0]
        finally:
            self.en_uso -= 1

    def cerrar(self) -> None:
        assert self.en_uso == 0, "se cerró el handle con un hilo todavía esperando sobre él"
        self.cerrado += 1
        self.linea.append("cerrar")


class _Loader:
    """El ``asyncio.subprocess.Process`` de ``skse64_loader.exe``: sale con un código tras N consultas."""

    def __init__(self, codigos: list[int | None]) -> None:
        self._codigos = codigos
        self.reapeado = False

    @property
    def returncode(self) -> int | None:
        return self._codigos.pop(0) if len(self._codigos) > 1 else self._codigos[0]


class _Escena:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
        self.raiz = (tmp_path / "juego").resolve()
        (self.raiz / "Data").mkdir(parents=True)
        for nombre in ("skse64_loader.exe", "SkyrimSE.exe"):
            (self.raiz / nombre).write_bytes(b"MZ")
        self.linea: list[str] = []
        self.eventos: list[object] = []
        self.lanzamientos: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.vigia = _Vigia([_SIN_JUEGO, _CON_JUEGO], [0], self.linea)
        self.loader = _Loader([0])
        self.construidos: list[tuple[PruebaDeJob, pathlib.Path]] = []
        self.manifest = SimpleNamespace(
            virtual_data_dir=self.raiz / "Data",
            job=VfsJob.create(
                instance_id="instancia",
                profile="NGIO",
                tool_id="ngio",
                payload={},
                timeout_seconds=60,
                expected_fingerprint="a" * 64,
                mutation_targets=(),
            ),
        )

        async def emitir(evento: object) -> None:
            self.linea.append(type(evento).__name__)
            self.eventos.append(evento)

        self.sink = SimpleNamespace(job_id=self.manifest.job.job_id, emit=emitir)

        async def lanzar(*args: Any, **kwargs: Any) -> _Loader:
            self.linea.append("spawn")
            self.lanzamientos.append((args, kwargs))
            return self.loader

        def construir(prueba: PruebaDeJob, ejecutable: pathlib.Path) -> _Vigia:
            self.construidos.append((prueba, ejecutable))
            return self.vigia

        async def reap(proceso: _Loader) -> None:
            self.linea.append("reap")
            proceso.reapeado = True

        validar: Callable[[object], None] = vfs_worker._validar_flag_ngio

        def validar_y_anotar(manifest: object) -> None:
            self.linea.append("flag")
            validar(manifest)

        monkeypatch.setattr(vfs_worker, "ProcesoVigilado", construir)
        monkeypatch.setattr(vfs_worker, "_validar_flag_ngio", validar_y_anotar)
        monkeypatch.setattr(vfs_worker, "_reap_sin_cancelables", reap)
        monkeypatch.setattr(vfs_worker, "_SONDEO_DE_SKYRIM_S", 0.001)
        monkeypatch.setattr(vfs_worker.asyncio, "create_subprocess_exec", lanzar)

    async def correr(self) -> vfs_worker.VfsToolExecution:
        handler = vfs_worker._default_session_handlers(PRUEBA)["ngio"]
        return await asyncio.wait_for(handler(self.manifest, self.sink), timeout=10)  # type: ignore[arg-type]


@pytest.fixture
def escena(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> _Escena:
    return _Escena(monkeypatch, tmp_path)


async def test_publica_el_skyrim_reconocido_y_su_codigo_de_salida(escena: _Escena) -> None:
    escena.vigia.salidas = [None, None, 0]

    resultado = await escena.correr()

    assert escena.construidos == [(PRUEBA, escena.raiz / "SkyrimSE.exe")]
    assert [type(e) for e in escena.eventos] == [VfsToolStartedEvent, VfsToolExitEvent]
    inicio, fin = escena.eventos
    assert (inicio.tool_pid, inicio.create_time) == (4321, 1700000000.25)  # type: ignore[attr-defined]
    assert fin.exit_code == 0  # type: ignore[attr-defined]
    assert (resultado.success, resultado.exit_code, resultado.message) == (True, 0, "")
    assert resultado.tool_result == {"skyrim_pid": 4321, "skyrim_create_time": 1700000000.25}
    assert escena.vigia.cerrado == 1


async def test_lo_ultimo_antes_de_abrir_el_juego_es_revisar_el_flag(escena: _Escena) -> None:
    """Primero se comprueba que el Job no tenga ya un Skyrim; entre el flag autorizado y el spawn no hay nada más."""
    await escena.correr()
    assert escena.linea[:4] == ["foto", "flag", "spawn", "foto"]


async def test_abre_el_loader_del_juego_atestado_sin_redirigir_su_salida(escena: _Escena) -> None:
    """En el rig, redirigir los handles estándar dio 0xc0000005 en SKSE antes de que Skyrim naciera."""
    await escena.correr()
    ((args, kwargs),) = escena.lanzamientos
    assert args == (str(escena.raiz / "skse64_loader.exe"),)
    assert set(kwargs) == {"cwd", "creationflags"}
    assert kwargs["cwd"] == str(escena.raiz)


async def test_un_codigo_de_salida_distinto_de_cero_no_es_exito(escena: _Escena) -> None:
    escena.vigia.salidas = [0xC0000005]
    resultado = await escena.correr()
    assert (resultado.success, resultado.exit_code) == (False, 0xC0000005)
    assert "3221225477" in resultado.message


async def test_si_ya_habia_un_skyrim_en_el_job_no_se_abre_otro(escena: _Escena) -> None:
    escena.vigia.fotos = [_CON_JUEGO]
    with pytest.raises(ValueError, match="ya había un Skyrim"):
        await escena.correr()
    assert escena.lanzamientos == []
    assert escena.vigia.cerrado == 1


async def test_la_revision_previa_saca_otra_foto_si_no_pudo_leer_a_alguien(escena: _Escena) -> None:
    escena.vigia.fotos = [_ILEGIBLE, _SIN_JUEGO, _CON_JUEGO]
    assert (await escena.correr()).success is True
    assert escena.linea[:4] == ["foto", "foto", "flag", "spawn"]


async def test_si_la_revision_previa_nunca_pudo_leer_el_job_no_se_lanza_y_se_dice_por_que(escena: _Escena) -> None:
    escena.vigia.fotos = [_ILEGIBLE]
    with pytest.raises(ValueError, match="ACCESS_DENIED"):
        await escena.correr()
    assert escena.lanzamientos == []
    assert escena.vigia.cerrado == 1


async def test_si_el_loader_falla_se_informa_su_codigo_sin_esperar_al_juego(escena: _Escena) -> None:
    escena.vigia.fotos = [_SIN_JUEGO]
    escena.loader = _Loader([None, None, 1])
    with pytest.raises(ValueError, match="loader de SKSE terminó con código 1"):
        await escena.correr()
    assert escena.eventos == []


async def test_si_el_juego_nacio_y_murio_sin_verse_se_corta_enseguida(escena: _Escena) -> None:
    """El loader sale después de crear a Skyrim: si ya salió y el Job no lo tiene, el juego se cerró solo.

    Sin este corte, el operador esperaba la ventana de arranque entera (dos minutos) sin un motivo.
    """
    escena.vigia.fotos = [_SIN_JUEGO]
    with pytest.raises(ValueError, match="se cerró antes de poder identificarlo"):
        await escena.correr()
    assert escena.linea.count("foto") == 1 + vfs_worker._FOTOS_SIN_SKYRIM
    assert escena.eventos == []
    assert escena.vigia.cerrado == 1


async def test_una_foto_incompleta_no_alcanza_para_decir_que_el_juego_murio(escena: _Escena) -> None:
    escena.vigia.fotos = [_SIN_JUEGO, *([_ILEGIBLE] * (vfs_worker._FOTOS_SIN_SKYRIM + 3)), _CON_JUEGO]
    assert (await escena.correr()).success is True


async def test_mientras_el_loader_vive_se_sigue_esperando_al_juego(escena: _Escena) -> None:
    escena.vigia.fotos = [*([_SIN_JUEGO] * (vfs_worker._FOTOS_SIN_SKYRIM + 5)), _CON_JUEGO]
    escena.loader = _Loader([None])
    assert (await escena.correr()).success is True
    assert escena.loader.reapeado is True, "el loader que sigue vivo se recolecta al terminar"


async def test_un_error_de_atribucion_no_publica_nada_y_suelta_el_handle(escena: _Escena) -> None:
    escena.vigia.fotos = [_SIN_JUEGO, AtribucionDeProcesoError("hay más de un SkyrimSE.exe en el mismo Job")]
    with pytest.raises(AtribucionDeProcesoError, match="más de un"):
        await escena.correr()
    assert escena.eventos == []
    assert escena.vigia.cerrado == 1


async def test_cancelar_no_cierra_el_handle_mientras_un_hilo_lo_espera(escena: _Escena) -> None:
    """El hilo que espera a Skyrim no se puede cancelar: primero termina y recién después se cierra su handle."""
    escena.vigia.salidas = [None]
    escena.vigia.bloqueo = threading.Event()
    escena.loader = _Loader([None])
    tarea = asyncio.create_task(escena.correr())
    assert await asyncio.to_thread(escena.vigia.esperando.wait, 10)

    tarea.cancel()
    await asyncio.sleep(0.05)
    assert not tarea.done(), "se abandonó al hilo con el handle en uso"
    assert escena.vigia.cerrado == 0
    escena.vigia.bloqueo.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea

    assert escena.vigia.cerrado == 1
    assert escena.loader.reapeado is True
    assert [type(e) for e in escena.eventos] == [VfsToolStartedEvent]


@pytest.mark.parametrize("falta", ["skse64_loader.exe", "SkyrimSE.exe"])
async def test_sin_loader_o_sin_juego_fisico_no_se_mira_ni_se_lanza_nada(escena: _Escena, falta: str) -> None:
    (escena.raiz / falta).unlink()
    with pytest.raises(ValueError, match="archivos físicos"):
        await escena.correr()
    assert escena.linea == []


async def test_un_data_que_no_se_llama_data_no_identifica_la_carpeta_del_juego(escena: _Escena) -> None:
    escena.manifest.virtual_data_dir = escena.raiz / "Otra"
    with pytest.raises(ValueError, match="Data"):
        await escena.correr()
    assert escena.linea == []


async def test_sin_la_prueba_de_identidad_del_worker_no_se_lanza_nada(escena: _Escena) -> None:
    with pytest.raises(ValueError, match="NGIO"):
        await vfs_worker._default_session_handlers()["ngio"](escena.manifest, escena.sink)  # type: ignore[arg-type]
    assert escena.linea == []


async def test_con_la_atribucion_apagada_el_worker_rechaza_aunque_tenga_su_prueba(
    escena: _Escena, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vfs_worker, "ATRIBUCION_DE_SKYRIM_VERIFICADA", False)
    with pytest.raises(ValueError, match="NGIO"):
        await escena.correr()
    assert escena.linea == []
