"""BodySlide Activación, PR B — censo de procesos antes y después de la corrida (D8, caso A9).

Propiedad: *con otro BodySlide u Outfit Studio abierto no se siembra la config, y una corrida que termina
con uno abierto nunca es un éxito*. Los dos comparten ``Config.xml``: el que está abierto pudo leer la
siembra (salida apuntando al staging) y guardarla al cerrarse.

El censo vive en ``BodySlideRunner.run_batch``, el único lugar por el que pasan la GUI y el agente.
La suite no mira los procesos de la máquina que la corre (``conftest``): los tests de acá inyectan la
lista, salvo el de A9, que abre un proceso real llamado ``BodySlide.exe``.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from typing import Any

import psutil
import pytest

from sky_claw.local.mo2.vfs_contracts import BODYSLIDE_EXECUTABLE_NAMES
from sky_claw.local.tools import bodyslide_procesos as bp
from sky_claw.local.tools.bodyslide_headless import ManifiestoArtefactos
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal
from sky_claw.local.tools.bodyslide_lanzador import PedidoDeLanzamiento, SalidaDelLanzamiento
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideResult, BodySlideRunner

_CONFIG = "<Config>\n  <TargetGame>4</TargetGame>\n</Config>\n"
_MANIFIESTO = ManifiestoArtefactos(
    nif_requeridos=1, nif_rutas=frozenset({"cuerpo.nif"}), verificado=True, procedencia="fixture"
)
_ABIERTO: dict[str, Any] = {"pid": 4242, "name": "BodySlide x64.exe", "exe": None}
_OUTFIT_STUDIO: dict[str, Any] = {"pid": 77, "name": "OutfitStudio x64.exe", "exe": None}


def _fijar(monkeypatch: pytest.MonkeyPatch, *por_llamada: object) -> list[int]:
    """Cada llamada al censo ve la lista que le toca (la última se repite); una excepción se lanza."""
    llamadas: list[int] = []

    def _vivos() -> object:
        vista = por_llamada[min(len(llamadas), len(por_llamada) - 1)]
        llamadas.append(1)
        if isinstance(vista, BaseException):
            raise vista
        return vista

    monkeypatch.setattr(bp, "_procesos_vivos", _vivos)
    return llamadas


# ---------------------------------------------------------------------------
# Qué cuenta como «BodySlide abierto»
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "nombre",
    [
        *sorted(BODYSLIDE_EXECUTABLE_NAMES),
        "BodySlide x64.exe",
        "BODYSLIDE.EXE",
        "OutfitStudio.exe",
        "OutfitStudio x64.exe",
    ],
)
def test_todo_ejecutable_de_bodyslide_o_outfit_studio_cuenta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, nombre: str
) -> None:
    _fijar(monkeypatch, [{"pid": 9, "name": nombre, "exe": None}])
    assert bp.procesos_de_bodyslide(tmp_path / "BodySlide.exe") == (bp.ProcesoDeBodySlide(9, nombre),)


@pytest.mark.parametrize("nombre", ["SkyrimSE.exe", "ModOrganizer.exe", "SkyClawApp.exe", "notas bodyslide.exe", None])
def test_un_proceso_ajeno_o_sin_nombre_no_cuenta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, nombre: str | None
) -> None:
    _fijar(monkeypatch, [{"pid": 9, "name": nombre, "exe": None}])
    assert bp.procesos_de_bodyslide(tmp_path / "BodySlide.exe") == ()


def test_la_misma_imagen_con_otro_nombre_cuenta(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """D8: identidad física (volumen y archivo), no solo el nombre."""
    exe = tmp_path / "BodySlide.exe"
    exe.write_bytes(b"MZ")
    otro = tmp_path / "otro.exe"
    otro.write_bytes(b"MZ")
    alias = tmp_path / "renombrado.exe"
    os.link(exe, alias)
    _fijar(
        monkeypatch,
        [{"pid": 1, "name": "renombrado.exe", "exe": str(alias)}, {"pid": 2, "name": "otro.exe", "exe": str(otro)}],
    )
    assert bp.procesos_de_bodyslide(exe) == (bp.ProcesoDeBodySlide(1, "renombrado.exe"),)


@pytest.mark.parametrize("falla", [psutil.Error("tabla ilegible"), OSError("denegado"), RuntimeError("roto")])
def test_una_tabla_de_procesos_ilegible_no_es_una_lista_vacia(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, falla: Exception
) -> None:
    _fijar(monkeypatch, falla)
    with pytest.raises(bp.CensoIlegibleError):
        bp.procesos_de_bodyslide(tmp_path / "BodySlide.exe")


# ---------------------------------------------------------------------------
# La corrida
# ---------------------------------------------------------------------------


class _Lanzador:
    """Construye lo que pide el manifiesto y termina bien: lo único que puede vetar el éxito es el censo."""

    def __init__(self) -> None:
        self.pedidos: list[PedidoDeLanzamiento] = []

    def rutas_del_log(self, exe: pathlib.Path) -> tuple[pathlib.Path, ...]:
        return (exe.parent / "Log_BS.txt",)

    async def lanzar(self, pedido: PedidoDeLanzamiento) -> SalidaDelLanzamiento:
        self.pedidos.append(pedido)
        (pathlib.Path(pedido.target) / "cuerpo.nif").write_bytes(b"\x00")
        (pedido.exe.parent / "Log_BS.txt").write_text("[#Log]\nAll sets processed successfully!\n", encoding="utf-8")
        return SalidaDelLanzamiento(stdout=b"", stderr=b"", return_code=0)


class _Escena:
    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.exe = tmp_path / "BodySlide" / "BodySlide.exe"
        self.exe.parent.mkdir()
        self.config = self.exe.parent / "Config.xml"
        self.config.write_text(_CONFIG, encoding="utf-8")
        self.destino = tmp_path / "game" / "BodySlide_Output" / "CBBE"
        self.destino.mkdir(parents=True)
        self.almacen = AlmacenDeJournal(tmp_path / "state" / "bodyslide_journal", endurecer=lambda _p: None)
        self.lanzador = _Lanzador()
        self.runner = BodySlideRunner(
            BodySlideConfig(
                bodyslide_exe=self.exe,
                game_path=tmp_path / "game",
                quiet_verified=True,
                expected_target_game=4,
                almacen_de_journal=self.almacen,
                lanzador=self.lanzador,
            )
        )

    async def correr(self) -> BodySlideResult:
        return await self.runner.run_batch(
            "CBBE", str(self.destino), manifest=_MANIFIESTO, preset="Zeroed", preset_verified=True
        )

    def nada_cambio(self) -> bool:
        return (
            self.config.read_text(encoding="utf-8") == _CONFIG
            and self.almacen.listar() == []
            and not self.lanzador.pedidos
        )


async def test_sin_nadie_abierto_la_corrida_mira_antes_y_despues_y_termina_bien(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    escena = _Escena(tmp_path)
    llamadas = _fijar(monkeypatch, [])
    resultado = await escena.correr()
    assert resultado.estado == "SUCCESS", resultado.message
    assert len(llamadas) == 2


@pytest.mark.parametrize("abierto", [_ABIERTO, _OUTFIT_STUDIO], ids=["bodyslide", "outfit_studio"])
async def test_a9_abierto_antes_de_la_corrida_no_siembra_ni_lanza(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, abierto: dict[str, Any]
) -> None:
    escena = _Escena(tmp_path)
    _fijar(monkeypatch, [abierto])
    resultado = await escena.correr()
    assert resultado.success is False
    assert resultado.estado == "PRECONDITION_FAILED"
    # El usuario tiene que saber qué cerrar y que alcanza con reintentar.
    assert abierto["name"] in resultado.message
    assert "Cerr" in resultado.message
    assert escena.nada_cambio()


async def test_si_no_se_puede_mirar_antes_no_siembra_ni_lanza(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    escena = _Escena(tmp_path)
    _fijar(monkeypatch, OSError("denegado"))
    resultado = await escena.correr()
    assert resultado.success is False
    assert resultado.estado == "PRECONDITION_FAILED"
    assert escena.nada_cambio()


async def test_abierto_durante_la_corrida_no_es_exito_y_la_config_se_restaura(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    escena = _Escena(tmp_path)
    _fijar(monkeypatch, [], [_ABIERTO])
    resultado = await escena.correr()
    assert resultado.success is False
    assert resultado.estado == "CONCURRENT_MODIFICATION"
    assert "BodySlide x64.exe" in resultado.message
    # La terminalidad de NUESTRA corrida está probada: la siembra no puede quedar en disco.
    assert escena.config.read_text(encoding="utf-8") == _CONFIG
    assert escena.almacen.listar() == []


async def test_si_no_se_puede_mirar_despues_no_es_exito(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    escena = _Escena(tmp_path)
    _fijar(monkeypatch, [], OSError("denegado"))
    resultado = await escena.correr()
    assert resultado.success is False
    assert resultado.estado == "EVIDENCE_INCOMPLETE"
    assert escena.config.read_text(encoding="utf-8") == _CONFIG
    assert escena.almacen.listar() == []


# ---------------------------------------------------------------------------
# A9 con un proceso real
# ---------------------------------------------------------------------------


def _orden_que_duerme(copia: pathlib.Path) -> tuple[list[str], dict[str, str]]:
    """Un ejecutable cualquiera copiado como *copia* que queda vivo hasta que el test lo mata."""
    entorno = dict(os.environ)
    if sys.platform == "win32":
        # El intérprete base, no el shim del venv: sus DLL se encuentran por PATH y su stdlib por PYTHONHOME.
        shutil.copy2(getattr(sys, "_base_executable", sys.executable), copia)
        entorno["PATH"] = os.pathsep.join([sys.base_prefix, entorno.get("PATH", "")])
        entorno["PYTHONHOME"] = sys.base_prefix
        return [str(copia), "-S", "-c", "import time; time.sleep(120)"], entorno
    dormir = shutil.which("sleep")
    assert dormir is not None
    shutil.copy2(dormir, copia)
    return [str(copia), "120"], entorno


@pytest.fixture()
def bodyslide_abierto(tmp_path: pathlib.Path) -> Iterator[Callable[[], subprocess.Popen[bytes]]]:
    """Abre un proceso real llamado ``BodySlide.exe`` fuera de la carpeta de la corrida."""
    abiertos: list[subprocess.Popen[bytes]] = []

    def _abrir() -> subprocess.Popen[bytes]:
        carpeta = tmp_path / "otra_instalacion"
        carpeta.mkdir()
        orden, entorno = _orden_que_duerme(carpeta / "BodySlide.exe")
        proceso = subprocess.Popen(  # noqa: S603 — ejecutable propio copiado a tmp_path
            orden, env=entorno, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        abiertos.append(proceso)
        return proceso

    yield _abrir
    for proceso in abiertos:
        proceso.kill()
        proceso.wait(timeout=30)


async def test_a9_con_un_proceso_real_abierto_se_rechaza_y_al_cerrarlo_corre(
    tmp_path: pathlib.Path,
    procesos_vivos_reales: Callable[[], list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
    bodyslide_abierto: Callable[[], subprocess.Popen[bytes]],
) -> None:
    # Arrange: el censo de producción sobre la tabla de procesos de verdad. Se deja solo el proceso de este test:
    # un BodySlide abierto en la máquina del desarrollador haría fallar la segunda corrida.
    escena = _Escena(tmp_path)
    proceso = bodyslide_abierto()
    monkeypatch.setattr(
        bp, "_procesos_vivos", lambda: [info for info in procesos_vivos_reales() if info["pid"] == proceso.pid]
    )
    assert proceso.poll() is None, "el proceso sustituto no arrancó: el test no probaría nada"
    # Act + Assert 1: con el proceso vivo no se toca nada.
    primera = await escena.correr()
    assert primera.estado == "PRECONDITION_FAILED"
    assert f"pid {proceso.pid}" in primera.message
    assert escena.nada_cambio()
    # Act + Assert 2: cerrado, el mismo pedido construye.
    proceso.kill()
    proceso.wait(timeout=30)
    segunda = await escena.correr()
    assert segunda.estado == "SUCCESS", segunda.message
