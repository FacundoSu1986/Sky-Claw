"""REV-02 / Paquete D R2 — F04: la reconstrucción de recovery está coordinada.

Contrato (mandato D R2 §5). Las dos prohibiciones que gobiernan este archivo:

  *"No aceptar ``recover_connection``, ``_operation_under_recovery`` ni la
   reapertura como exclusión cross-process por su nombre."*
  *"No afirmar que evitar anidamiento demuestra protección de reconstrucción."*

Por eso ninguno de estos tests comprueba que una función se llame de cierta
manera ni que exista un ``async with``: comprueban, **en ejecución**, que cada
sentencia de reconstrucción ocurre mientras la exclusión cross-process está
efectivamente tomada (``DENTRO``), y que la profundidad de anidamiento es 1.

La sonda que originó estos tests y su salida cruda están en
``F04_EVIDENCIA.txt`` junto a los logs ``81_f04_sonda.txt`` y
``82_f04b_bootstrap.txt``.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
from typing import Any

import aiosqlite
import pytest

from sky_claw.app.core import db_lifecycle as dl
from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager


class _Traza:
    """Registro ordenado de adquisiciones de ``async_bootstrap_lock`` y SQL."""

    def __init__(self) -> None:
        self.eventos: list[str] = []
        self.profundidad = 0
        self.profundidad_maxima = 0
        self.sql: list[tuple[bool, str]] = []  # (dentro_de_exclusion, sentencia)

    def instalar(self, monkeypatch: pytest.MonkeyPatch) -> None:
        original_lock = dl.async_bootstrap_lock
        original_execute = aiosqlite.Connection._execute
        traza = self

        def lock_espia(destination: Any, *, timeout: float) -> Any:
            cm = original_lock(destination, timeout=timeout)

            class _Espia:
                async def __aenter__(self) -> Any:
                    traza.profundidad += 1
                    traza.profundidad_maxima = max(traza.profundidad_maxima, traza.profundidad)
                    traza.eventos.append(f"ENTER prof={traza.profundidad}")
                    return await cm.__aenter__()

                async def __aexit__(self, *exc: Any) -> Any:
                    traza.eventos.append(f"EXIT  prof={traza.profundidad - 1}")
                    traza.profundidad -= 1
                    return await cm.__aexit__(*exc)

            return _Espia()

        async def execute_espia(conn_self: Any, fn: Any, *args: Any, **kwargs: Any) -> Any:
            sql = args[0] if args and isinstance(args[0], str) else ""
            if sql.strip():
                traza.sql.append((traza.profundidad > 0, sql))
            return await original_execute(conn_self, fn, *args, **kwargs)

        monkeypatch.setattr(dl, "async_bootstrap_lock", lock_espia)
        monkeypatch.setattr(aiosqlite.Connection, "_execute", execute_espia)

    def sentencias(self, *claves: str) -> list[tuple[bool, str]]:
        objetivo = [c.upper() for c in claves]
        return [(dentro, sql) for dentro, sql in self.sql if any(c in sql.upper() for c in objetivo)]


async def _recovery_completa(manager: DatabaseLifecycleManager, db: pathlib.Path) -> aiosqlite.Connection:
    """Ejecuta una ventana de recovery real: rename + reapertura."""
    conn_vieja = await manager.get_connection(db)
    async with manager.recover_connection(db, conn_vieja) as reabrir:
        backup = db.with_suffix(".bak")
        if backup.exists():
            backup.unlink()
        db.replace(backup)
        async with reabrir() as conn_nueva, conn_nueva.execute("SELECT 1") as cur:
            await cur.fetchone()
    return conn_vieja


# ---------------------------------------------------------------------------
# F04-1 — la reconstrucción ocurre DENTRO de la exclusión cross-process
# ---------------------------------------------------------------------------


async def test_f04_1_reconstruccion_corre_dentro_de_la_exclusion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Todo el DDL/pragmas de reconstrucción cae DENTRO del bootstrap.

    Es el núcleo del contrato, y por eso se mide por posición y no por nombre:
    se registra, para cada sentencia, si en ese instante la exclusión estaba
    tomada. ``L_path`` y ``_init_lock`` son ``asyncio.Lock``/``threading.Lock``
    y NO cruzan procesos; ``async_bootstrap_lock`` es la única que sí.
    """
    traza = _Traza()
    traza.instalar(monkeypatch)
    db = tmp_path / "f04_reconstruccion.db"
    manager = DatabaseLifecycleManager()
    try:
        await _recovery_completa(manager, db)
    finally:
        with contextlib.suppress(BaseException):
            await manager.shutdown_all()

    reconstruccion = traza.sentencias("journal_mode", "synchronous", "foreign_keys", "temp_store")
    assert reconstruccion, (
        "no se observó NINGUNA sentencia de reconstrucción: el espía no estaba activo cuando "
        f"corrió la reapertura y la aserción siguiente sería vacua. Eventos: {traza.eventos}"
    )
    fuera = [sql.strip().splitlines()[0] for dentro, sql in reconstruccion if not dentro]
    assert not fuera, (
        "estas sentencias de reconstrucción corrieron FUERA de la exclusión cross-process "
        f"(sólo protegidas por locks que no cruzan procesos): {fuera}"
    )


# ---------------------------------------------------------------------------
# F04-2 — abrir el bootstrap ANTES de reconstruir (orden, no anidamiento)
# ---------------------------------------------------------------------------


async def test_f04_2_la_exclusion_se_toma_antes_de_reconstruir(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El primer SQL de reconstrucción es posterior al ``ENTER`` del bootstrap.

    El mandato advierte que evitar anidamiento NO demuestra protección: son dos
    hechos independientes. Éste congela el ORDEN — el lock se toma antes, no
    después, de tocar el archivo reconstruido.
    """
    traza = _Traza()
    traza.instalar(monkeypatch)
    db = tmp_path / "f04_orden.db"
    manager = DatabaseLifecycleManager()
    try:
        await _recovery_completa(manager, db)
    finally:
        with contextlib.suppress(BaseException):
            await manager.shutdown_all()

    entradas = [i for i, ev in enumerate(traza.eventos) if ev.startswith("ENTER")]
    assert entradas, "la exclusión no se tomó NUNCA durante la reapertura"

    reconstruccion = traza.sentencias("journal_mode")
    assert reconstruccion, "no se observó la conversión WAL de la conexión nueva"

    # ``journal_mode`` dentro del bootstrap implica ENTER previo; se deja
    # explícito el número de entradas para que una futura pérdida del lock no
    # pase como "el orden sigue bien".
    assert len(entradas) >= 1, f"se esperaba al menos una entrada; eventos: {traza.eventos}"
    assert all(dentro for dentro, _ in reconstruccion), (
        "journal_mode corrió fuera de la exclusión: la conversión WAL es justo la que dos "
        "procesos simultáneos dejan en SQLITE_READONLY"
    )


# ---------------------------------------------------------------------------
# F04-3 — profundidad 1: no hay anidamiento sobre el mismo recurso
# ---------------------------------------------------------------------------


async def test_f04_3_sin_anidamiento_sobre_el_mismo_recurso(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La profundidad máxima de la exclusión es 1 durante toda la ventana.

    El contrato no es ``>= 1`` ni ``== 2``: es EXACTAMENTE 1. ``>= 1`` deja pasar
    el anidamiento; y el anidamiento (``== 2``) no es la única infracción —la
    profundidad 0 significa que la reapertura corrió sin exclusión, que es peor—.
    Se midió con un mutante que retira el ``async_bootstrap_lock`` de
    ``_init_single``: la profundidad cae a 0 y este test lo mata. El nombre de
    este test habla de anidamiento, pero lo que mide es la cota exacta; el
    anidamiento puro lo contrasta F04-3b contra el mecanismo.

    Este test no afirma protección de reconstrucción —eso es F04-1 y F04-2—;
    afirma lo que dice: que la profundidad es exactamente 1 en toda la ventana.
    """
    traza = _Traza()
    traza.instalar(monkeypatch)
    db = tmp_path / "f04_anidamiento.db"
    manager = DatabaseLifecycleManager()
    try:
        await _recovery_completa(manager, db)
    finally:
        with contextlib.suppress(BaseException):
            await manager.shutdown_all()

    assert traza.profundidad_maxima == 1, (
        f"profundidad máxima {traza.profundidad_maxima} (se esperaba 1: ni 2 por anidar, ni 0 "
        "por no estar la reapertura bajo exclusión). "
        f"Eventos: {traza.eventos}"
    )
    assert traza.profundidad == 0, f"quedó una exclusión sin liberar: prof={traza.profundidad}"


async def test_f04_3b_anidar_agota_el_presupuesto_sin_progresar(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anidar no bloquea ni espera: agota el presupuesto y aborta.

    Complemento discriminante de F04-3. Su aserción es una COTA exacta
    (``profundidad_maxima == 1``), y en la práctica la mata cualquier mutante
    que lleve la profundidad a 0 o a 2. Eso es correcto, pero deja una pregunta
    abierta: ¿la profundidad 2 se detecta porque el anidamiento produce una
    profundidad observable, o porque revienta por timeout antes de medir nada?
    Se midió: el mutante de anidamiento revienta con ``BootstrapLockError:
    timeout intraproceso`` en el ``setup`` de la ventana, así que la aserción de
    profundidad NUNCA llega a evaluarse en ese escenario. Declarar CLOSED con ese
    único respaldo sería el verde falso-positivo que el mandato prohíbe.

    Éste afirma la conducta observable directamente sobre el mecanismo de
    producción: ``async_bootstrap_lock`` sobre el mismo destino, dos veces, con
    un presupuesto corto. Por el contrato del propio módulo, el presupuesto
    puede impedir ESPERAR y REINTENTAR —nunca el primer intento— y si la
    adquisición concluye fuera de plazo se falla con ``BootstrapLockError`` en
    vez de entregar el contexto.

    La captura es deliberadamente AMPLIA (``BaseException``) y el veredicto se
    decide después, sobre el tipo y el mensaje. ``pytest.raises`` sólo acepta
    las excepciones de su tupla: cuando este test se contrastó contra un mutante
    de reentrada silenciosa, el mutante murió con ``RuntimeError: release
    unlocked lock`` —una excepción del ``asyncio.Lock`` que ni siquiera hereda de
    ``Exception`` en todas las versiones— y la aserción nunca llegó a mirar el
    hecho que le importa. Con ``BaseException`` el test dice qué observó en vez
    de depender de qué tipo decidió alguien envolver.

    No afirma nada sobre protección de reconstrucción: eso es F04-1 y F04-2.
    """
    from sky_claw.app.core.bootstrap_lock import BootstrapLockError, async_bootstrap_lock

    destino = tmp_path / "presupuesto.db"
    entregado = False
    capturada: BaseException | None = None

    async with async_bootstrap_lock(destino, timeout=5.0):
        inicio = asyncio.get_running_loop().time()
        try:
            async with async_bootstrap_lock(destino, timeout=0.2):
                entregado = True
        except BaseException as exc:  # noqa: BLE001 - el tipo se juzga abajo
            capturada = exc
        transcurrido = asyncio.get_running_loop().time() - inicio

    assert not entregado, (
        "el segundo intento ENTREGÓ el contexto: el lock intraproceso se comportó como "
        "reentrante y el anidamiento habría pasado inadvertido"
    )
    assert isinstance(capturada, BootstrapLockError), (
        f"anidar debe fallar como BootstrapLockError de timeout, no como {type(capturada).__name__}: {capturada}"
    )
    assert "timeout intraproceso" in str(capturada), (
        f"el error no identifica el timeout intraproceso del presupuesto: {capturada}"
    )
    assert transcurrido >= 0.2, (
        f"el segundo intento falló en {transcurrido:.3f}s: no agotó el presupuesto de 0.2s, "
        "así que falló por otra razón y esta aserción no gobierna el anidamiento"
    )


# ---------------------------------------------------------------------------
# F04-4 — la cuarentena sobrevive a la reapertura y se levanta al final
# ---------------------------------------------------------------------------


async def test_f04_4_cuarentena_se_levanta_solo_al_cerrar_la_ventana(
    tmp_path: pathlib.Path,
) -> None:
    """Durante la ventana el path está cuarentenado; al cerrarla, liberado.

    ``recover_connection`` documenta que el ``finally`` levantaba la cuarentena
    "por el mero hecho de que la ventana hubiera terminado". El contrato ahora
    exige ``cuarentena_propia and reconstruido``. Este test mide el estado en
    los dos extremos: si la cuarentena se levantara antes de tiempo, un
    ``operation()`` hermano abriría una conexión sobre el archivo a medio
    reconstruir.
    """
    db = tmp_path / "f04_cuarentena.db"
    manager = DatabaseLifecycleManager()
    clave = manager._resolve_key(db)
    try:
        conn_vieja = await manager.get_connection(db)
        assert clave not in manager._quarantined_paths, "el path arranca cuarentenado sin motivo"

        async with manager.recover_connection(db, conn_vieja) as reabrir:
            assert clave in manager._quarantined_paths, (
                "durante la ventana el path NO está cuarentenado: un operation() hermano podría "
                "abrir una conexión sobre el archivo que el rename se va a llevar"
            )
            backup = db.with_suffix(".bak")
            if backup.exists():
                backup.unlink()
            db.replace(backup)
            async with reabrir() as conn_nueva, conn_nueva.execute("SELECT 1") as cur:
                await cur.fetchone()
            assert clave in manager._quarantined_paths, (
                "la cuarentena se levantó al cerrar el boundary de reapertura, antes de cerrar "
                "la ventana: el criterio es ``cuarentena_propia and reconstruido`` al final"
            )

        assert clave not in manager._quarantined_paths, (
            "la ventana cerró con reconstrucción confirmada y la cuarentena quedó puesta: el "
            "path quedaría inservible hasta un manager nuevo"
        )
    finally:
        with contextlib.suppress(BaseException):
            await manager.shutdown_all()


# ---------------------------------------------------------------------------
# F04-5 — una ventana que NO reconstruye deja el path fail-closed
# ---------------------------------------------------------------------------


async def test_f04_5_ventana_sin_reconstruir_deja_el_path_cuarentenado(
    tmp_path: pathlib.Path,
) -> None:
    """Salir limpio sin llamar a ``reabrir()`` NO es recovery exitosa.

    Control negativo de F04-4: si la cuarentena se levantara con sólo "no hubo
    excepción", una ventana que nunca reconstruyó devolvería el path a servicio
    sin conexión nueva y sin que nadie se enterara.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseConnectionQuarantinedError

    db = tmp_path / "f04_sin_reabrir.db"
    manager = DatabaseLifecycleManager()
    clave = manager._resolve_key(db)
    try:
        conn_vieja = await manager.get_connection(db)
        with pytest.raises(DatabaseConnectionQuarantinedError) as info:
            async with manager.recover_connection(db, conn_vieja):
                # Cuerpo deliberadamente vacío: no se llama a ``reabrir()``.
                pass
        assert "without reopening" in str(info.value), f"el error no explica que faltó la reapertura: {info.value}"
        assert clave in manager._quarantined_paths, (
            "la ventana no reconstruyó y aun así se levantó la cuarentena: el path volvería a "
            "servicio sin conexión nueva"
        )
    finally:
        with contextlib.suppress(BaseException):
            await manager.shutdown_all()
