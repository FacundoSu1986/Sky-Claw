"""REV-02 / Paquete D R2 — F01: la conexión abandonada de ``_init_single``.

Contrato (mandato D R2 §2). Ante fallo al SALIR de la exclusión de bootstrap,
``_init_single`` publicaba la conexión DESPUÉS del ``async with``, así que en ese
camino la conexión nunca llegaba a ``self._connections``. La limpieza del
``except`` estaba condicionada a

    if conn is not None and self._connections.get(path_str) is conn:

condición FALSA justamente en el caso de la fuga. Resultado medido por la
auditoría independiente: ``closed=False``, ``registered=False`` y la conexión
abandonada.

Lo que estos tests exigen, y por qué el oráculo anterior no servía
=====================================================================
El test previo reconocía la fuga en su propio comentario ("el lifecycle NO cerró
nada: la conexión quedó sin dueño y su cierre lo hace el arnés") y la limpiaba
con ``_cerrar_arnes``. Un contrato no puede declararse GREEN cuando su oráculo
documenta la fuga y la tapa con limpieza de emergencia.

Acá el cierre de ARNÉS NO EXISTE: si la producción no cierra, el test falla.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
from typing import Any

import pytest

from sky_claw.app.core import db_lifecycle as dl_mod
from sky_claw.app.core.db_lifecycle import DatabaseLifecycleManager

# ---------------------------------------------------------------------------
# Instrumentación: se observa el cierre REAL de la conexión abandonada
# ---------------------------------------------------------------------------


class _ObservadorDeCierres:
    """Registra ``close()`` sobre las conexiones ``aiosqlite`` bajo prueba.

    Se parchea la CLASE, no una instancia: la conexión que ``_init_single`` abre
    todavía no existe cuando el test se arma.
    """

    def __init__(self) -> None:
        self.abiertas: list[Any] = []
        self.cierre_confirmado: list[Any] = []
        self.cierre_intentado: list[Any] = []
        self._original_close: Any = None

    def instalar(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import aiosqlite

        self._original_close = aiosqlite.Connection.close
        observador = self

        async def close_instrumentado(conn_self: Any) -> Any:
            observador.cierre_intentado.append(conn_self)
            resultado = await observador._original_close(conn_self)
            observador.cierre_confirmado.append(conn_self)
            return resultado

        monkeypatch.setattr(aiosqlite.Connection, "close", close_instrumentado)

        # ``aiosqlite.connect`` se envuelve para saber CUÁLES conexiones existen,
        # distinguiéndolas de las que el harness pudiera abrir.
        original_connect = aiosqlite.connect

        def connect_instrumentado(*args: Any, **kwargs: Any) -> Any:
            conn = original_connect(*args, **kwargs)
            self.abiertas.append(conn)
            return conn

        monkeypatch.setattr(aiosqlite, "connect", connect_instrumentado)

    def sin_cerrar(self) -> list[Any]:
        """Conexiones abiertas que nunca confirmaron cierre."""
        return [c for c in self.abiertas if c not in self.cierre_confirmado]

    def cierres_de(self, conn: Any) -> int:
        """Cuántas veces se INTENTÓ cerrar esa conexión (detector de doble cierre)."""
        return sum(1 for c in self.cierre_intentado if c is conn)


class _SalidaQueFalla:
    """Gestor que delega en el real y falla al SALIR."""

    def __init__(self, interno: Any, fallo: BaseException) -> None:
        self._interno = interno
        self._fallo = fallo

    async def __aenter__(self) -> Any:
        return await self._interno.__aenter__()

    async def __aexit__(self, *exc: Any) -> Any:
        await self._interno.__aexit__(*exc)
        raise self._fallo


def _fallo_de_liberacion(mensaje: str = "fallo inyectado al LIBERAR la exclusión") -> BaseException:
    return OSError(mensaje)


def _instalar_bootstrap_que_falla_al_salir(monkeypatch: pytest.MonkeyPatch, fallo: BaseException) -> None:
    real = dl_mod.async_bootstrap_lock

    def envuelto(destino: Any, **kwargs: Any) -> Any:
        return _SalidaQueFalla(real(destino, **kwargs), fallo)

    monkeypatch.setattr(dl_mod, "async_bootstrap_lock", envuelto)


# ---------------------------------------------------------------------------
# F01-1 — el cierre es PRODUCTIVO y CONFIRMADO, sin ayuda del arnés
# ---------------------------------------------------------------------------


async def test_f01_1_salida_fallida_cierra_la_conexion_productivamente(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fallo al salir de la exclusión ⇒ la conexión la cierra la PRODUCCIÓN.

    Es el núcleo de F01. Sin este cierre, la conexión queda viva, fuera del
    registro y sin dueño: nadie la va a cerrar nunca, y ``shutdown_all()``
    declara un cierre completo que no ocurrió.
    """
    observador = _ObservadorDeCierres()
    observador.instalar(monkeypatch)
    _instalar_bootstrap_que_falla_al_salir(monkeypatch, _fallo_de_liberacion())

    db = tmp_path / "f01_cierre_productivo.db"
    lifecycle = DatabaseLifecycleManager()
    try:
        with pytest.raises(OSError) as info:
            await lifecycle.get_connection(db)
        assert "LIBERAR" in str(info.value), f"se esperaba la excepción de liberación: {info.value!r}"

        # El criterio: NINGUNA conexión abierta quedó sin cierre confirmado.
        pendientes = observador.sin_cerrar()
        assert not pendientes, (
            "la producción abandonó conexiones sin cerrar tras el fallo de salida: "
            f"{len(pendientes)} de {len(observador.abiertas)} abiertas. "
            "El oráculo anterior lo tapaba con limpieza de arnés; acá no hay red."
        )
    finally:
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-2 — ni publicación utilizable ni entrada fantasma
# ---------------------------------------------------------------------------


async def test_f01_2_salida_fallida_no_publica_ni_deja_entrada_fantasma(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tras el fallo de salida, el path no sirve conexiones: ni registro ni atajo."""
    from sky_claw.app.core.db_lifecycle import DatabaseConnectionQuarantinedError

    observador = _ObservadorDeCierres()
    observador.instalar(monkeypatch)
    _instalar_bootstrap_que_falla_al_salir(monkeypatch, _fallo_de_liberacion())

    db = tmp_path / "f01_sin_entrada.db"
    clave = str(db.resolve())
    lifecycle = DatabaseLifecycleManager()
    try:
        with pytest.raises(OSError):
            await lifecycle.get_connection(db)

        if observador.sin_cerrar():
            # Cierre NO confirmado: ownership retenido y path fail-closed. La
            # entrada retenida NO puede servir trabajo nuevo.
            assert clave in lifecycle._quarantined_paths, (
                "hay una conexión sin cerrar y el path NO quedó en cuarentena: "
                "seguiría sirviendo trabajo sobre una conexión de cierre incierto"
            )
            with pytest.raises(DatabaseConnectionQuarantinedError):
                await lifecycle.get_connection(db)
        else:
            # Cierre confirmado: no debe quedar entrada fantasma.
            assert clave not in lifecycle._connections, (
                "el cierre se confirmó pero el path quedó REGISTRADO: "
                "get_connection() devolvería una entrada que no corresponde a ninguna conexión viva"
            )
    finally:
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-3 — la excepción primaria se conserva
# ---------------------------------------------------------------------------


async def test_f01_3_la_excepcion_primaria_sobrevive_al_cierre(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El error de salida es el que se propaga: el cierre no lo reemplaza."""
    observador = _ObservadorDeCierres()
    observador.instalar(monkeypatch)
    fallo = _fallo_de_liberacion("primaria: no se pudo liberar")
    _instalar_bootstrap_que_falla_al_salir(monkeypatch, fallo)

    db = tmp_path / "f01_primaria.db"
    lifecycle = DatabaseLifecycleManager()
    try:
        with pytest.raises(OSError) as info:
            await lifecycle.get_connection(db)
        assert info.value is fallo, (
            f"se propagó otra excepción ({info.value!r}) en vez de la primaria ({fallo!r}): "
            "un cierre que falla no puede tapar el error que lo motivó"
        )
    finally:
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-4 — la cancelación llega con su identidad
# ---------------------------------------------------------------------------


async def test_f01_4_la_cancelacion_al_salir_conserva_su_identidad(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``CancelledError`` al salir: se propaga como cancelación, y se cierra igual."""
    observador = _ObservadorDeCierres()
    observador.instalar(monkeypatch)
    _instalar_bootstrap_que_falla_al_salir(monkeypatch, asyncio.CancelledError("cancelado al salir"))

    db = tmp_path / "f01_cancelacion.db"
    lifecycle = DatabaseLifecycleManager()
    try:
        with pytest.raises(asyncio.CancelledError):
            await lifecycle.get_connection(db)
        # Y aun cancelando, la conexión no puede quedar abandonada.
        pendientes = observador.sin_cerrar()
        assert not pendientes, (
            f"la cancelación al salir dejó {len(pendientes)} conexión(es) sin cierre confirmado: "
            "el cierre corre blindado y debe completarse aunque cancelen al llamador"
        )
    finally:
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-5 — sin reapertura especulativa
# ---------------------------------------------------------------------------


async def test_f01_5_no_hay_reapertura_especulativa(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un fallo de salida NO dispara una apertura de reemplazo por su cuenta.

    Reabrir tras un cierre incierto puede pisar un file lock que sigue tomado.
    La única salida legítima es reintentar desde el llamador.
    """
    observador = _ObservadorDeCierres()
    observador.instalar(monkeypatch)
    _instalar_bootstrap_que_falla_al_salir(monkeypatch, _fallo_de_liberacion())

    db = tmp_path / "f01_sin_reapertura.db"
    lifecycle = DatabaseLifecycleManager()
    try:
        with pytest.raises(OSError):
            await lifecycle.get_connection(db)
        # Se abrió UNA sola conexión, la del intento, y no más. El ``<= 2``
        # anterior no gobernaba nada: un mutante que reabría una conexión de
        # reemplazo tras el cierre pasaba igual. El número exacto es el
        # contrato — un intento fallido abre exactamente una conexión.
        assert len(observador.abiertas) == 1, (
            f"se abrieron {len(observador.abiertas)} conexiones para un solo intento fallido: "
            "se está reabriendo especulativamente tras el fallo de salida"
        )
    finally:
        await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-6 — cierre NO confirmado: ownership retenido y path fail-closed
# ---------------------------------------------------------------------------


class _CierreQueNoSeConfirma:
    """``close()`` que falla: la conexión NO se confirma cerrada.

    Es el escenario que F01-2 sólo cubría por la rama del ``if``: sin este caso,
    borrar la retención de ownership no rompía ninguna aserción.
    """

    def __init__(self, observador: _ObservadorDeCierres) -> None:
        self._observador = observador

    def instalar(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import aiosqlite

        original = aiosqlite.Connection.close
        observador = self._observador

        async def close_que_falla(conn_self: Any) -> Any:
            observador.cierre_intentado.append(conn_self)
            # Se delega en el real para no dejar el fd vivo, pero se REPORTA
            # fallo: el criterio de "confirmado" es lo que el llamador observa.
            await original(conn_self)
            raise OSError("fallo inyectado: el cierre no se confirma")

        monkeypatch.setattr(aiosqlite.Connection, "close", close_que_falla)


async def test_f01_6_cierre_no_confirmado_retiene_ownership_y_cuarentena(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si el cierre NO se confirma, la conexión se registra y el path queda cerrado.

    Mandato §2: "si el cierre no se confirma, se retiene ownership y el path
    queda fail-closed". Sin el registro no hay quién reintente el cierre;
    sin la cuarentena el path sigue sirviendo trabajo sobre una conexión de
    estado incierto.
    """
    from sky_claw.app.core.db_lifecycle import DatabaseConnectionQuarantinedError

    observador = _ObservadorDeCierres()
    observador.instalar(monkeypatch)
    _CierreQueNoSeConfirma(observador).instalar(monkeypatch)
    _instalar_bootstrap_que_falla_al_salir(monkeypatch, _fallo_de_liberacion())

    db = tmp_path / "f01_no_confirmado.db"
    clave = str(db.resolve())
    lifecycle = DatabaseLifecycleManager()
    try:
        with pytest.raises(OSError) as info:
            await lifecycle.get_connection(db)
        assert "LIBERAR" in str(info.value), "la excepción primaria debe seguir siendo la de salida"

        retenida = lifecycle._connections.get(clave)
        assert retenida is not None, (
            "el cierre no se confirmó y el path NO quedó registrado: la conexión "
            "quedó sin dueño y shutdown_all() no va a poder reintentar su cierre"
        )
        assert clave in lifecycle._quarantined_paths, (
            "el cierre no se confirmó y el path no quedó en cuarentena: "
            "seguiría sirviendo trabajo sobre una conexión de estado incierto"
        )
        with pytest.raises(DatabaseConnectionQuarantinedError):
            await lifecycle.get_connection(db)
    finally:
        # ``shutdown_all()`` reintenta el cierre retenido y —como el cierre sigue
        # sin confirmarse— propaga el error. Eso es el contrato, no un fallo del
        # test: se silencia acá para que las aserciones de arriba sean la señal.
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()


# ---------------------------------------------------------------------------
# F01-7 — la cancelación que interrumpe el cierre NO aborta el cierre
# ---------------------------------------------------------------------------


async def test_f01_7_cancelacion_durante_el_cierre_no_deja_la_conexion_a_medias(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La tarea se cancela MIENTRAS corre el cierre: el cierre blindado se completa.

    F01-4 cancelaba ANTES del cierre, así que un cierre sin blindaje pasaba
    igual. Acá la cancelación llega durante ``close()``: es el caso en que
    ``shielded`` decide, porque deja a terceros con una conexión a medio cerrar.
    """
    observador = _ObservadorDeCierres()
    observador.instalar(monkeypatch)

    import aiosqlite

    original = aiosqlite.Connection.close
    # Barrera: el cierre avisa que ESTÁ EN VUELO, y el test cancela recién ahí.
    # Sin la barrera la cancelación puede caer en ``aiosqlite.connect`` y el
    # test dejaría de discriminar ``shielded`` (era el defecto del primer
    # intento: la conexión se cerraba porque nunca se llamó a ``close``).
    cierre_en_vuelo = asyncio.Event()

    async def close_lento(conn_self: Any) -> Any:
        observador.cierre_intentado.append(conn_self)
        cierre_en_vuelo.set()
        # Punto de suspensión real donde entra la cancelación.
        await asyncio.sleep(0.2)
        resultado = await original(conn_self)
        observador.cierre_confirmado.append(conn_self)
        return resultado

    monkeypatch.setattr(aiosqlite.Connection, "close", close_lento)

    # El bootstrap falla al salir con cancelación; además se cancela la tarea
    # mientras el cierre de rescate está en vuelo.
    _instalar_bootstrap_que_falla_al_salir(monkeypatch, asyncio.CancelledError("cancelado al salir"))

    db = tmp_path / "f01_cancel_cierre.db"
    lifecycle = DatabaseLifecycleManager()
    tarea = asyncio.create_task(lifecycle.get_connection(db))
    try:
        await asyncio.wait_for(cierre_en_vuelo.wait(), timeout=10.0)
        tarea.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tarea

        pendientes = observador.sin_cerrar()
        assert not pendientes, (
            f"la cancelación durante el cierre dejó {len(pendientes)} conexión(es) sin confirmar: "
            "el cierre de rescate debe correr blindado y completarse"
        )
    finally:
        with contextlib.suppress(BaseException):
            await lifecycle.shutdown_all()
