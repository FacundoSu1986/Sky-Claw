"""H-2 / D-10 — lo que ``SupervisorAgent.start()`` abre, ``start()`` lo cierra.

El defecto: las aperturas corrían ANTES del ``try`` y los cierres eran una fila
de ``await`` dentro del ``finally``. Si fallaba abrir el journal, la base de
estado quedaba abierta; si fallaba un cierre, se salteaban los siguientes. Cada
conexión SQLite viva es un hilo no-daemon de aiosqlite, así que el proceso no
terminaba nunca: el usuario cerraba la ventana y Sky-Claw seguía corriendo.

Acá se ejercen las tres salidas (falla una apertura, falla un cierre, llega una
cancelación en pleno cierre) sobre TODOS los pasos, y una vez de punta a punta
con el supervisor real en otro proceso, que es donde el cuelgue se ve.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import os
import pathlib
import subprocess
import sys
import textwrap
from unittest.mock import AsyncMock, MagicMock

import pytest

from sky_claw.app.orchestrator.supervisor import SupervisorAgent

RAIZ = pathlib.Path(__file__).resolve().parent.parent

#: Aperturas de ``start()``, en orden. Agregar una rompe el ancla AST de abajo
#: hasta que se la suma acá, y eso la mete en los tests de comportamiento.
APERTURAS = (
    "db.init_db",
    "journal.open",
    "snapshot_manager.initialize",
    "_lock_manager.initialize",
    "_event_bus.start",
)

#: Cierres de ``start()``, en el orden que exige el apagado
#: (``test_orchestration_composition.py::test_shutdown_order_invariante``).
CIERRES = (
    "_tool_dispatcher.drain",
    "_event_bus.stop",
    "_lock_manager.close",
    "journal.close",
    "db.close",
    "_cerrar_coordinacion_propia",
)


class _Arnes:
    """Supervisor sin ``__init__``: registra qué pasos corren y deja romper uno."""

    def __init__(self) -> None:
        self.corridos: list[str] = []
        self.terminados: list[str] = []
        self.fallas: dict[str, BaseException] = {}
        self.pausa_en: str | None = None
        self.en_pausa = asyncio.Event()
        self.soltar = asyncio.Event()

        sup = SupervisorAgent.__new__(SupervisorAgent)
        sup._listo = asyncio.Event()
        sup.interface = MagicMock()
        for ruta in (*APERTURAS, *CIERRES):
            *padre, metodo = ruta.split(".")
            destino = sup
            if padre:
                if not hasattr(sup, padre[0]):
                    setattr(sup, padre[0], MagicMock())
                destino = getattr(sup, padre[0])
            setattr(destino, metodo, AsyncMock(side_effect=self._paso(ruta)))

        sup._run_daemons_and_interface = AsyncMock(side_effect=self._paso("cuerpo"))
        self.sup = sup

    def _paso(self, nombre: str):
        async def _correr(*_a: object, **_k: object) -> None:
            self.corridos.append(nombre)
            if self.pausa_en == nombre:
                self.en_pausa.set()
                await self.soltar.wait()
            if nombre in self.fallas:
                raise self.fallas[nombre]
            self.terminados.append(nombre)

        return _correr

    async def arrancar_hasta_la_pausa(self) -> asyncio.Task[None]:
        """Lanza ``start()`` y vuelve en medio del cierre pausado; si nunca llega, falla (no cuelga)."""
        tarea = asyncio.create_task(self.sup.start())
        pausa = asyncio.create_task(self.en_pausa.wait())
        await asyncio.wait({tarea, pausa}, return_when=asyncio.FIRST_COMPLETED)
        if not pausa.done():
            pausa.cancel()
            pytest.fail(f"start() terminó sin correr {self.pausa_en}: {tarea.exception()!r}; corrió {self.corridos}")
        return tarea

    @property
    def cierres(self) -> tuple[str, ...]:
        return tuple(p for p in self.corridos if p in CIERRES)


@pytest.mark.parametrize("apertura", APERTURAS)
async def test_si_falla_una_apertura_se_cierra_todo(apertura: str) -> None:
    arnes = _Arnes()
    arnes.fallas[apertura] = OSError("no se pudo abrir")

    with pytest.raises(OSError, match="no se pudo abrir"):
        await arnes.sup.start()

    assert arnes.cierres == CIERRES
    assert not arnes.sup._listo.is_set()


@pytest.mark.parametrize("momento", [*APERTURAS, "cuerpo"])
async def test_si_cancelan_al_supervisor_se_cierra_todo(momento: str) -> None:
    """El cierre de todos los días: la GUI cancela al supervisor, ya andando o arrancando."""
    arnes = _Arnes()
    arnes.pausa_en = momento
    tarea = await arnes.arrancar_hasta_la_pausa()

    tarea.cancel()

    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert arnes.cierres == CIERRES


async def test_si_se_rompe_un_demonio_se_cierra_todo() -> None:
    arnes = _Arnes()
    arnes.fallas["cuerpo"] = ValueError("demonio roto")

    with pytest.raises(ValueError, match="demonio roto"):
        await arnes.sup.start()

    assert arnes.cierres == CIERRES


@pytest.mark.parametrize("cierre", CIERRES)
async def test_si_un_cierre_sale_cancelado_corren_los_demas(cierre: str) -> None:
    """``CancelledError`` no es ``Exception``: un ``except Exception`` cortaría la fila."""
    arnes = _Arnes()
    arnes.fallas[cierre] = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await arnes.sup.start()

    assert arnes.cierres == CIERRES


@pytest.mark.parametrize("cierre", CIERRES)
async def test_si_falla_un_cierre_corren_los_demas(cierre: str, caplog: pytest.LogCaptureFixture) -> None:
    arnes = _Arnes()
    arnes.fallas[cierre] = RuntimeError("cierre roto")

    with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match="cierre roto"):
        await arnes.sup.start()

    assert arnes.cierres == CIERRES
    assert any(r.exc_info and "cierre roto" in str(r.exc_info[1]) for r in caplog.records)


async def test_si_fallan_todos_los_cierres_igual_corren_todos() -> None:
    arnes = _Arnes()
    arnes.fallas = {cierre: RuntimeError(cierre) for cierre in CIERRES}

    with pytest.raises(RuntimeError, match=CIERRES[0]):
        await arnes.sup.start()

    assert arnes.cierres == CIERRES


async def test_un_cierre_roto_no_tapa_el_error_de_arranque() -> None:
    """El usuario tiene que ver por qué no arrancó, no el tropiezo del cierre."""
    arnes = _Arnes()
    arnes.fallas["journal.open"] = OSError("journal inaccesible")
    arnes.fallas["_lock_manager.close"] = RuntimeError("cierre roto")

    with pytest.raises(OSError, match="journal inaccesible"):
        await arnes.sup.start()

    assert arnes.cierres == CIERRES


@pytest.mark.parametrize("cierre", CIERRES)
async def test_una_cancelacion_en_pleno_cierre_no_deja_nada_abierto(cierre: str) -> None:
    """Cerrar la app mientras el supervisor ya se estaba cerrando.

    El paso en curso termina, corren los que faltan y recién ahí sale la
    cancelación. Se cancela dos veces: un ``shield`` a secas sólo aguanta una.
    """
    arnes = _Arnes()
    arnes.pausa_en = cierre
    tarea = await arnes.arrancar_hasta_la_pausa()

    for _ in range(2):
        tarea.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert not tarea.done()
    arnes.soltar.set()

    with pytest.raises(asyncio.CancelledError):
        await tarea
    assert tuple(p for p in arnes.terminados if p in CIERRES) == CIERRES


async def test_una_cancelacion_en_pleno_cierre_no_tapa_el_error_de_arranque() -> None:
    arnes = _Arnes()
    arnes.fallas["journal.open"] = OSError("journal inaccesible")
    arnes.pausa_en = "db.close"
    tarea = await arnes.arrancar_hasta_la_pausa()
    tarea.cancel()
    await asyncio.sleep(0)
    arnes.soltar.set()

    with pytest.raises(OSError, match="journal inaccesible"):
        await tarea
    assert arnes.cierres == CIERRES


async def test_el_cierre_normal_no_lanza_y_respeta_el_orden() -> None:
    arnes = _Arnes()

    await arnes.sup.start()

    assert tuple(arnes.corridos) == (*APERTURAS, "cuerpo", *CIERRES)


def _metodo(nombre: str) -> ast.AsyncFunctionDef:
    arbol = ast.parse(textwrap.dedent(inspect.getsource(SupervisorAgent)))
    return next(n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == nombre)


def test_toda_apertura_esta_adentro_del_bloque_protegido() -> None:
    """Ancla que enumera: ningún ``await`` de ``start()`` queda sin su cierre.

    Una apertura nueva en ``_abrir_recursos`` rompe la igualdad hasta sumarla a
    ``APERTURAS``; un ``await`` suelto en ``start()``, antes del ``try``, también.
    """
    aperturas = [
        ast.unparse(n.value.func).removeprefix("self.")
        for n in ast.walk(_metodo("_abrir_recursos"))
        if isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
    ]
    assert tuple(aperturas) == APERTURAS

    start = _metodo("start")
    primero = next(s for s in start.body if not isinstance(s, ast.Expr))
    assert isinstance(primero, ast.Try)
    assert [ast.unparse(s) for s in primero.body] == [
        "await self._abrir_recursos()",
        "await self._run_daemons_and_interface()",
    ]


#: Supervisor REAL en otro proceso: si algo queda abierto, el proceso no termina.
_GUION = """
import asyncio, pathlib, sys
from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager
from sky_claw.app.orchestrator.supervisor import SupervisorAgent
from sky_claw.app.security.path_validator import PathValidator

caso, dueno = sys.argv[1:]
aqui = pathlib.Path.cwd()

async def main():
    # "gui": AppContext comparte su lifecycle y lo cierra él, después del supervisor.
    lifecycle = DatabaseLifecycleManager() if dueno == "gui" else None
    sup = SupervisorAgent(path_validator=PathValidator(roots=[aqui]), lifecycle=lifecycle)

    async def no_abre():
        raise OSError("falla inyectada")

    async def nada():
        return None

    cerrar_locks = sup._lock_manager.close

    async def cierra_y_falla():
        await cerrar_locks()  # lo suyo lo suelta: se mira si los DEMÁS se cierran
        raise OSError("falla inyectada")

    if caso == "arranque":
        sup.journal.open = no_abre
    else:
        sup._run_daemons_and_interface = nada
        sup._lock_manager.close = cierra_y_falla
    try:
        await sup.start()
    except OSError as error:
        print("start:", error, flush=True)
    finally:
        if lifecycle is not None:
            await lifecycle.shutdown_all()
    return sup

# Referencia viva, como la que guarda la GUI: que no lo salve el recolector.
vivo = asyncio.run(main())
print("fin del programa", flush=True)
"""


@pytest.mark.parametrize("dueno", ["propio", "gui"])
@pytest.mark.parametrize("caso", ["arranque", "cierre"])
def test_el_proceso_termina_solo(caso: str, dueno: str, tmp_path: pathlib.Path) -> None:
    mo2 = tmp_path / "MO2"
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    casa = tmp_path / "casa"
    casa.mkdir()
    entorno = {
        **os.environ,
        "MO2_PATH": str(mo2),
        "HOME": str(casa),
        "USERPROFILE": str(casa),
        "LOCALAPPDATA": str(casa),
        "SKYCLAW_ISOLATED": "1",
        "PYTHONPATH": str(RAIZ),
        "PYTHONIOENCODING": "utf-8",
    }
    try:
        fin = subprocess.run(
            [sys.executable, "-c", _GUION, caso, dueno],
            cwd=tmp_path,
            env=entorno,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except subprocess.TimeoutExpired as colgado:
        pytest.fail(f"el proceso quedó colgado: {colgado.stdout!r}")

    assert "start: falla inyectada" in fin.stdout, fin.stderr
    assert "fin del programa" in fin.stdout, fin.stderr
    assert fin.returncode == 0, fin.stderr
