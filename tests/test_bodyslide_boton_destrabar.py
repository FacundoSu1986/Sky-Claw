"""El botón «Volver a la configuración anterior» de «Forjar Cuerpos» (orden del propietario, 2026-12-24).

Es ``restore-original`` sin terminal: el operador confirma en la ventana y Sky-Claw autoriza y restaura en el acto.

Propiedad: *la ventana exige las mismas pruebas que la CLI y el arranque, y las dos escrituras corren bajo el lock
de BodySlide*. Y para el usuario: *el botón aparece solo cuando puede funcionar; si no, se ve qué hacer*.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import pathlib
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from nicegui import Client, core, ui

from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.gui.controllers import bodyslide_traba_controller as ctl
from sky_claw.app.gui.controllers.ritual_runner import STORE_KEY_RITUAL_FEEDBACK, tomar_single_flight_de_rituales
from sky_claw.app.gui.state.reactive_store import ReactiveStore, get_store, reset_store_for_tests
from sky_claw.app.gui.views import forge_dashboard as fd
from sky_claw.app_context import AppContext
from sky_claw.local.tools import bodyslide_journal as bj
from sky_claw.local.tools import bodyslide_operador as bo
from sky_claw.local.tools import bodyslide_procesos as bp
from sky_claw.local.tools.bodyslide_journal import EstadoDelJournal, IdentidadDeProceso, Veredicto
from sky_claw.local.tools.bodyslide_operador import AccionDelOperadorRechazadaError, AccionDelOperadorSinConfirmarError
from sky_claw.local.tools.output_targets import BODYSLIDE_MESHES_RESOURCE_ID
from sky_claw.local.tools.rollback_reconciler import restaurar_config_de_bodyslide_por_operador
from tests.test_bodyslide_restaurar_original import (  # noqa: F401 - fixtures compartidas
    AJENO,
    EVIDENCIA,
    ORIGINAL,
    _maquina_fija,
    _pendiente,
    almacen,
    duenio_muerto,
    exe_dir,
)
from tests.test_candado_de_proceso_muerto import _morir_con_el_candado

RAIZ = pathlib.Path(__file__).resolve().parents[1]
_E = EstadoDelJournal


@pytest.fixture(autouse=True)
def _nada_abierto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bp, "_procesos_vivos", lambda: [])


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> Any:
    manager = DistributedLockManager(
        tmp_path / "locks.db", default_ttl=5.0, max_retries=1, backoff_base=0.01, backoff_max=0.02
    )
    await manager.initialize()
    yield manager
    await manager.close()


@pytest.fixture
def contexto(
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    lock_manager: Any,
) -> Any:
    """Lo que ``AppContext`` usa para el botón, con sus métodos reales."""
    monkeypatch.setattr(bj, "AlmacenDeJournal", lambda: almacen)
    runner = SimpleNamespace(config=SimpleNamespace(bodyslide_exe=exe_dir / "BodySlide.exe"))
    ctx = SimpleNamespace(
        bodyslide_cableado=SimpleNamespace(runner=lambda: runner),
        lock_manager=lock_manager,
        avisos_de_bodyslide=(),
        mo2=None,
    )
    for nombre in ("estado_de_bodyslide", "restaurar_config_de_bodyslide", "_exe_de_bodyslide"):
        setattr(ctx, nombre, getattr(AppContext, nombre).__get__(ctx))
    return ctx


def _trabado(
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio: IdentidadDeProceso | None,
) -> pathlib.Path:
    ruta = _pendiente(almacen, exe_dir, duenio)
    (exe_dir / "Config.xml").write_bytes(AJENO)
    return ruta


def _aviso(store: ReactiveStore) -> dict[str, str]:
    return store.get(STORE_KEY_RITUAL_FEEDBACK)


# --------------------------------------------------------------------------- de punta a punta


async def test_un_clic_copia_lo_actual_repone_lo_anterior_y_deja_construir(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    _trabado(almacen, exe_dir, duenio_muerto)
    store = ReactiveStore()
    await ctl.mirar_traba(store=store, app_context=contexto)
    assert ctl.traba_de_bodyslide(store)["restaurable"] is True

    assert await ctl.volver_a_la_config_anterior(store=store, app_context=contexto) is True

    assert (exe_dir / "Config.xml").read_bytes() == ORIGINAL
    assert almacen.listar() == []
    (copia,) = almacen.directorio_de_copias.iterdir()
    assert (copia / "Config.xml").read_bytes() == AJENO
    assert _aviso(store)["type"] == "positive"
    assert str(copia) in _aviso(store)["text"]
    assert ctl.traba_de_bodyslide(store) is None, "destrabado: el panel no puede seguir ofreciendo el botón"
    assert any(ctl.EVIDENCIA_DE_LA_VENTANA in r.getMessage() for r in caplog.records)


# --------------------------------------------------------------------------- cuándo aparece el botón


@pytest.mark.parametrize("estado", list(_E), ids=lambda e: e.value)
@pytest.mark.parametrize("cambiada", [False, True], ids=["igual", "cambiada"])
async def test_el_boton_aparece_solo_si_el_clic_puede_funcionar(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
    estado: EstadoDelJournal,
    cambiada: bool,
) -> None:
    _pendiente(almacen, exe_dir, duenio_muerto, estado)
    if cambiada:
        (exe_dir / "Config.xml").write_bytes(AJENO)
    visto = await contexto.estado_de_bodyslide()
    assert visto.mensajes, "un journal pendiente siempre se explica"
    store = ReactiveStore()
    hecho = await ctl.volver_a_la_config_anterior(store=store, app_context=contexto)
    if visto.restaurable:
        assert hecho is True
        assert almacen.listar() == []
    else:
        assert not (cambiada and hecho), "se podía restaurar y no se ofreció"


async def test_con_el_duenio_vivo_no_hay_boton_y_dice_que_reabras(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
) -> None:
    """La corrida quedó trabada en ESTA sesión: Sky-Claw es el dueño y las pruebas lo exigen muerto."""
    _trabado(almacen, exe_dir, IdentidadDeProceso.actual())
    visto = await contexto.estado_de_bodyslide()
    assert visto.restaurable is False
    assert "volvé a abrir Sky-Claw" in visto.mensajes[0]
    assert ctl.TEXTO_DEL_BOTON in visto.mensajes[0]
    store = ReactiveStore()
    assert await ctl.volver_a_la_config_anterior(store=store, app_context=contexto) is False
    assert (exe_dir / "Config.xml").read_bytes() == AJENO
    assert len(almacen.listar()) == 1


async def test_sin_nada_pendiente_no_hay_panel(contexto: Any) -> None:
    store = ReactiveStore()
    await ctl.mirar_traba(store=store, app_context=contexto)
    assert ctl.traba_de_bodyslide(store) is None


async def test_sin_bodyslide_configurado_no_falla(contexto: Any) -> None:
    contexto.bodyslide_cableado = None
    visto = await contexto.estado_de_bodyslide()
    assert (visto.mensajes, visto.restaurable) == ((), False)
    with pytest.raises(AccionDelOperadorRechazadaError):
        await contexto.restaurar_config_de_bodyslide(EVIDENCIA)


async def test_una_corrida_en_curso_no_se_cuenta_como_traba(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    lock_manager: Any,
) -> None:
    """Construyendo (también desde el agente u otro Sky-Claw) el journal está abierto: no hay nada que destrabar."""
    _pendiente(almacen, exe_dir, IdentidadDeProceso.actual(), _E.LANZADO)
    assert (await contexto.estado_de_bodyslide()).mensajes
    assert await lock_manager.acquire_lock(BODYSLIDE_MESHES_RESOURCE_ID, "bodyslide-tool", ttl=30.0)
    assert await contexto.estado_de_bodyslide() == bo.EstadoParaLaVentana()


async def test_el_candado_de_un_sky_claw_muerto_no_esconde_ni_frena_el_boton(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
    tmp_path: pathlib.Path,
) -> None:
    """Hermano del arranque: el otro Sky-Claw murió con éste abierto. No es una corrida en curso."""
    _trabado(almacen, exe_dir, duenio_muerto)
    _morir_con_el_candado(tmp_path / "locks.db")
    assert (await contexto.estado_de_bodyslide()).restaurable is True
    assert "Listo" in await contexto.restaurar_config_de_bodyslide(EVIDENCIA)
    assert (exe_dir / "Config.xml").read_bytes() == ORIGINAL


def test_el_aviso_de_lo_salteado_tambien_mira_la_configuracion(
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    assert bo.avisos_de_recuperacion_salteada(almacen, True) == ()
    _pendiente(almacen, exe_dir, duenio_muerto)
    assert len(bo.avisos_de_recuperacion_salteada(almacen, True)) == 1


async def test_una_corrida_que_empieza_mientras_se_mira_tampoco(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    lock_manager: Any,
) -> None:
    loop = asyncio.get_running_loop()
    real = bo.estado_para_la_ventana

    def _empieza_una(*args: Any, **kwargs: Any) -> Any:
        toma = lock_manager.acquire_lock(BODYSLIDE_MESHES_RESOURCE_ID, "bodyslide-tool", ttl=30.0)
        assert asyncio.run_coroutine_threadsafe(toma, loop).result(10)
        _pendiente(almacen, exe_dir, IdentidadDeProceso.actual(), _E.LANZADO)
        return real(*args, **kwargs)

    monkeypatch.setattr(bo, "estado_para_la_ventana", _empieza_una)
    assert await contexto.estado_de_bodyslide() == bo.EstadoParaLaVentana()


async def test_una_corrida_que_termina_mientras_se_mira_tampoco(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    lock_manager: Any,
) -> None:
    """Si el recurso estaba tomado al empezar, lo leído puede ser de la corrida que recién suelta: no se cuenta."""
    loop = asyncio.get_running_loop()
    real = bo.estado_para_la_ventana
    toma = await lock_manager.acquire_lock(BODYSLIDE_MESHES_RESOURCE_ID, "bodyslide-tool", ttl=30.0)
    _pendiente(almacen, exe_dir, IdentidadDeProceso.actual(), _E.LANZADO)

    def _termina_la_otra(*args: Any, **kwargs: Any) -> Any:
        visto = real(*args, **kwargs)
        suelta = lock_manager.release_lock(BODYSLIDE_MESHES_RESOURCE_ID, "bodyslide-tool", acquired_at=toma.acquired_at)
        assert asyncio.run_coroutine_threadsafe(suelta, loop).result(10) is True
        return visto

    monkeypatch.setattr(bo, "estado_para_la_ventana", _termina_la_otra)
    assert await contexto.estado_de_bodyslide() == bo.EstadoParaLaVentana()


async def test_lo_pendiente_de_otro_bodyslide_no_se_muestra(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    tmp_path: pathlib.Path,
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    """No frena a esta ventana y su botón no podría cerrarlo."""
    otro = tmp_path / "otro-bodyslide"
    otro.mkdir()
    (otro / "Config.xml").write_bytes(ORIGINAL)
    _trabado(almacen, otro, duenio_muerto)
    assert await contexto.estado_de_bodyslide() == bo.EstadoParaLaVentana()


async def test_una_publicacion_a_medias_tambien_se_explica_sin_boton(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """También frena la próxima construcción, y no la cierra este botón. Se mira con el MO2 abierto, como al construir."""
    vistas: list[Any] = []

    def _diagnosticar(_ruta: pathlib.Path, *, mods_dir: pathlib.Path | None, **_: Any) -> Any:
        vistas.append(mods_dir)
        return bj.DiagnosticoDelPendiente(bj.SalidaDelPendiente.REABRIR_PUBLICACION, "queda en 'D:/rescate'")

    contexto.mo2 = SimpleNamespace(mods_dir=tmp_path / "mods")
    monkeypatch.setattr(bo, "listar_publicaciones", lambda _almacen: [tmp_path / "publicacion.json"])
    monkeypatch.setattr(bo, "diagnosticar_publicacion", _diagnosticar)
    monkeypatch.setattr(bo, "leer_publicacion", lambda _almacen, _ruta: (_ for _ in ()).throw(OSError("disco")))
    visto = await contexto.estado_de_bodyslide()
    assert visto.restaurable is False
    assert "D:/rescate" in visto.mensajes[0]
    assert vistas == [tmp_path / "mods"]


# --------------------------------------------------------------------------- fail-closed


async def test_con_bodyslide_abierto_no_toca_nada(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    ruta = _trabado(almacen, exe_dir, duenio_muerto)
    antes = ruta.read_bytes()
    monkeypatch.setattr(bp, "_procesos_vivos", lambda: [{"pid": 7, "name": "OutfitStudio x64.exe", "exe": None}])
    store = ReactiveStore()
    assert await ctl.volver_a_la_config_anterior(store=store, app_context=contexto) is False
    assert "OutfitStudio x64.exe" in _aviso(store)["text"]
    assert (ruta.read_bytes(), (exe_dir / "Config.xml").read_bytes()) == (antes, AJENO)


async def test_con_el_recurso_tomado_no_se_autoriza_nada(
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
    lock_manager: Any,
) -> None:
    ruta = _trabado(almacen, exe_dir, duenio_muerto)
    antes = ruta.read_bytes()
    assert await lock_manager.acquire_lock(BODYSLIDE_MESHES_RESOURCE_ID, "bodyslide-tool", ttl=30.0)
    with pytest.raises(AccionDelOperadorRechazadaError, match="en uso"):
        await restaurar_config_de_bodyslide_por_operador(
            almacen=almacen, exe=exe_dir / "BodySlide.exe", lock_manager=lock_manager, evidencia=EVIDENCIA
        )
    assert ruta.read_bytes() == antes
    assert not almacen.directorio_de_copias.exists()


async def test_las_dos_escrituras_corren_en_una_sola_toma_del_lock(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
    lock_manager: Any,
) -> None:
    """Entre la copia y la restauración no puede entrar otra corrida: la misma lease cubre las dos."""
    from sky_claw.local.tools import rollback_reconciler as rr

    _trabado(almacen, exe_dir, duenio_muerto)
    loop = asyncio.get_running_loop()
    leases: list[Any] = []

    def _espiar(nombre: str) -> None:
        real = getattr(rr, nombre)

        def _con_lease(*args: Any, **kwargs: Any) -> Any:
            info = asyncio.run_coroutine_threadsafe(
                lock_manager.get_lock_info(BODYSLIDE_MESHES_RESOURCE_ID), loop
            ).result(10)
            assert info is not None and not info.is_expired, f"{nombre} corrió sin el lock"
            leases.append((nombre, info.acquired_at))
            return real(*args, **kwargs)

        monkeypatch.setattr(rr, nombre, _con_lease)

    _espiar("autorizar_restauracion")
    _espiar("recuperar_journal")
    await contexto.restaurar_config_de_bodyslide(EVIDENCIA)
    assert [nombre for nombre, _ in leases] == ["autorizar_restauracion", "recuperar_journal"]
    assert leases[0][1] == leases[1][1]
    assert await lock_manager.get_lock_info(BODYSLIDE_MESHES_RESOURCE_ID) is None, "al terminar se suelta"


async def test_si_se_pierde_el_lock_no_se_cuenta_como_exito_ni_como_rechazo(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    from sky_claw.app.db.locks import LockLeaseLostError
    from sky_claw.local.tools import rollback_reconciler as rr

    async def _lease_perdida(*, accion: Any, **_: Any) -> None:
        await accion()
        raise LockLeaseLostError("la lease venció")

    _trabado(almacen, exe_dir, duenio_muerto)
    monkeypatch.setattr(rr, "_bajo_el_lock_del_ritual", _lease_perdida)
    with pytest.raises(AccionDelOperadorSinConfirmarError) as fallo:
        await contexto.restaurar_config_de_bodyslide(EVIDENCIA)
    (copia,) = almacen.directorio_de_copias.iterdir()
    assert str(copia) in str(fallo.value)


async def test_sin_cambios_ajenos_no_escribe_y_lo_dice(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    ruta = _pendiente(almacen, exe_dir, duenio_muerto)
    antes = ruta.read_bytes()
    with pytest.raises(AccionDelOperadorRechazadaError, match="nadie cambió"):
        await contexto.restaurar_config_de_bodyslide(EVIDENCIA)
    assert ruta.read_bytes() == antes
    assert not almacen.directorio_de_copias.exists()


@pytest.mark.parametrize("evidencia", ["", "   "])
async def test_sin_evidencia_se_rechaza(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
    evidencia: str,
) -> None:
    ruta = _trabado(almacen, exe_dir, duenio_muerto)
    antes = ruta.read_bytes()
    with pytest.raises(AccionDelOperadorRechazadaError, match="evidencia"):
        await contexto.restaurar_config_de_bodyslide(evidencia)
    assert ruta.read_bytes() == antes


async def test_si_la_restauracion_no_cierra_no_se_cuenta_como_exito(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    _trabado(almacen, exe_dir, duenio_muerto)
    from sky_claw.local.tools import rollback_reconciler as rr

    monkeypatch.setattr(
        rr, "recuperar_journal", lambda ruta, **_: bj.InformeDeRecuperacion(Veredicto.RESTORE_FAILED, ruta, "disco")
    )
    store = ReactiveStore()
    assert await ctl.volver_a_la_config_anterior(store=store, app_context=contexto) is False
    (copia,) = almacen.directorio_de_copias.iterdir()
    assert _aviso(store)["type"] == "negative"
    assert str(copia) in _aviso(store)["text"], "la copia existe: hay que decir dónde"
    assert "no se cambió nada" not in _aviso(store)["text"].lower()


@pytest.mark.parametrize("fallo", ["disco", "cambio_otra_vez", "registro_incierto"])
async def test_si_falla_el_mensaje_y_el_panel_dicen_lo_mismo(
    contexto: Any,
    monkeypatch: pytest.MonkeyPatch,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
    fallo: str,
) -> None:
    """«Volvé a intentar» solo si el botón sigue ahí. Si no, reabrir Sky-Claw, que es lo que termina de reponerla."""
    from sky_claw.local.tools import rollback_reconciler as rr

    _trabado(almacen, exe_dir, duenio_muerto)
    with monkeypatch.context() as roto:
        if fallo == "disco":

            def _disco(*_: Any) -> None:
                raise OSError("disco")

            roto.setattr(bj, "_reemplazar_atomico", _disco)
        elif fallo == "cambio_otra_vez":
            real = rr.recuperar_journal

            def _guardan_en_el_medio(*args: Any, **kwargs: Any) -> Any:
                (exe_dir / "Config.xml").write_bytes(AJENO + b"<!-- otra vez -->")
                return real(*args, **kwargs)

            roto.setattr(rr, "recuperar_journal", _guardan_en_el_medio)
        else:
            transicionar = bj._transicionar

            def _sin_releer(*args: Any, **kwargs: Any) -> Any:
                transicionar(*args, **kwargs)
                raise bj.TransicionSinConfirmarError("no se pudo releer")

            roto.setattr(bj, "_transicionar", _sin_releer)
        store = ReactiveStore()
        assert await ctl.volver_a_la_config_anterior(store=store, app_context=contexto) is False

    texto = _aviso(store)["text"]
    (copia,) = almacen.directorio_de_copias.iterdir()
    assert str(copia) in texto
    assert "--bodyslide" not in texto, "en la ventana no se manda a la terminal"
    ofrecido = ctl.traba_de_bodyslide(store)["restaurable"]
    assert ofrecido is (fallo == "cambio_otra_vez")
    assert ("volvé a intentar" in texto.lower()) is ofrecido
    assert ("volvé a abrirlo" in texto.lower()) is not ofrecido
    if ofrecido:
        assert await ctl.volver_a_la_config_anterior(store=store, app_context=contexto) is True
    else:
        bj.recuperar_todos(almacen=almacen, identidad_actual=bj.identidad_actual(exe_dir), exe_dir=exe_dir)
    assert (almacen.listar(), (exe_dir / "Config.xml").read_bytes()) == ([], ORIGINAL), "lo que se le dijo, funciona"


async def test_un_resultado_incierto_no_se_cuenta_como_rechazo() -> None:
    async def _incierto(_evidencia: str) -> Any:
        raise AccionDelOperadorSinConfirmarError("no se pudo releer")

    async def _estado() -> Any:
        raise OSError("disco")

    store = ReactiveStore()
    ctx = SimpleNamespace(restaurar_config_de_bodyslide=_incierto, estado_de_bodyslide=_estado)
    assert await ctl.volver_a_la_config_anterior(store=store, app_context=ctx) is False
    assert "no se pudo confirmar" in _aviso(store)["text"].lower()


# --------------------------------------------------------------------------- un clic a la vez


async def test_no_corre_con_un_ritual_en_curso_ni_dos_veces() -> None:
    llamadas = 0
    seguir = asyncio.Event()

    async def _lenta(_evidencia: str) -> str:
        nonlocal llamadas
        llamadas += 1
        await seguir.wait()
        return "listo"

    async def _estado() -> Any:
        return bo.EstadoParaLaVentana()

    ctx = SimpleNamespace(restaurar_config_de_bodyslide=_lenta, estado_de_bodyslide=_estado)
    ocupado = ReactiveStore()
    assert tomar_single_flight_de_rituales(ocupado, "loot")
    assert await ctl.volver_a_la_config_anterior(store=ocupado, app_context=ctx) is False
    assert llamadas == 0

    store = ReactiveStore()
    primero = asyncio.create_task(ctl.volver_a_la_config_anterior(store=store, app_context=ctx))
    await asyncio.sleep(0)
    assert await ctl.volver_a_la_config_anterior(store=store, app_context=ctx) is False
    seguir.set()
    assert await primero is True
    assert llamadas == 1
    assert tomar_single_flight_de_rituales(store, "loot"), "al terminar se suelta"


@pytest.mark.parametrize("app_context", [None, SimpleNamespace()])
async def test_antes_de_terminar_de_arrancar_avisa(app_context: Any) -> None:
    store = ReactiveStore()
    await ctl.mirar_traba(store=store, app_context=app_context)
    assert await ctl.volver_a_la_config_anterior(store=store, app_context=app_context) is False
    assert "arrancando" in _aviso(store)["text"]


# --------------------------------------------------------------------------- lecturas que se cruzan


async def test_una_lectura_vieja_no_vuelve_a_mostrar_el_boton_ya_resuelto(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    """Abrir la tarjeta y restaurar miran la traba por separado: la que empezó antes puede terminar después."""
    _trabado(almacen, exe_dir, duenio_muerto)
    leer = contexto.estado_de_bodyslide
    leyo, seguir = asyncio.Event(), asyncio.Event()

    async def _lenta() -> Any:
        visto = await leer()
        leyo.set()
        await seguir.wait()
        return visto

    store = ReactiveStore()
    contexto.estado_de_bodyslide = _lenta
    vieja = asyncio.create_task(ctl.mirar_traba(store=store, app_context=contexto))
    await leyo.wait()
    contexto.estado_de_bodyslide = leer
    assert await ctl.volver_a_la_config_anterior(store=store, app_context=contexto) is True
    seguir.set()
    await vieja
    assert ctl.traba_de_bodyslide(store) is None


async def test_si_la_ultima_lectura_falla_vale_la_anterior() -> None:
    """Lo que se descarta es lo viejo frente a algo más nuevo YA publicado, no toda lectura superpuesta."""
    seguir = asyncio.Event()

    async def _buena() -> Any:
        await seguir.wait()
        return bo.EstadoParaLaVentana(("qué hacer",))

    async def _rota() -> Any:
        raise OSError("disco")

    store = ReactiveStore()
    anterior = asyncio.create_task(
        ctl.mirar_traba(store=store, app_context=SimpleNamespace(estado_de_bodyslide=_buena))
    )
    await asyncio.sleep(0)
    await ctl.mirar_traba(store=store, app_context=SimpleNamespace(estado_de_bodyslide=_rota))
    seguir.set()
    await anterior
    assert ctl.traba_de_bodyslide(store) == {"mensajes": ["qué hacer"], "restaurable": False}


# --------------------------------------------------------------------------- el aviso de lo que el arranque destrabó


@pytest.mark.parametrize("veredicto", list(Veredicto), ids=lambda v: v.value)
def test_solo_un_rescate_del_arranque_se_avisa(veredicto: Veredicto, tmp_path: pathlib.Path) -> None:
    informe = bj.InformeDeRecuperacion(veredicto, tmp_path / "x.json", "quedó en 'D:/MO2/.skyclaw/rescate'")
    avisos = bo.avisos_de_publicaciones_recuperadas([informe])
    assert bool(avisos) is (veredicto is Veredicto.RESTAURADO)
    if avisos:
        assert "D:/MO2/.skyclaw/rescate" in avisos[0]


async def test_el_aviso_del_arranque_se_ve_hasta_que_se_cierra(contexto: Any) -> None:
    contexto.avisos_de_bodyslide = ("volvió la versión anterior",)
    store = ReactiveStore()
    await ctl.mirar_traba(store=store, app_context=contexto)
    assert ctl.traba_de_bodyslide(store) == {"mensajes": ["volvió la versión anterior"], "restaurable": False}
    ctl.descartar_avisos(store=store, app_context=contexto)
    assert ctl.traba_de_bodyslide(store) is None
    await ctl.mirar_traba(store=store, app_context=contexto)
    assert ctl.traba_de_bodyslide(store) is None


async def test_cerrar_un_aviso_no_esconde_lo_que_sigue_trabado(
    contexto: Any,
    almacen: bj.AlmacenDeJournal,  # noqa: F811
    exe_dir: pathlib.Path,  # noqa: F811
    duenio_muerto: IdentidadDeProceso,  # noqa: F811
) -> None:
    _trabado(almacen, exe_dir, duenio_muerto)
    contexto.avisos_de_bodyslide = ("volvió la versión anterior",)
    store = ReactiveStore()
    await ctl.mirar_traba(store=store, app_context=contexto)
    assert len(ctl.traba_de_bodyslide(store)["mensajes"]) == 2
    assert ctl.hay_avisos_de_bodyslide(store) is True
    ctl.descartar_avisos(store=store, app_context=contexto)
    assert ctl.hay_avisos_de_bodyslide(store) is False
    visto = ctl.traba_de_bodyslide(store)
    assert (len(visto["mensajes"]), visto["restaurable"]) == (1, True)


# --------------------------------------------------------------------------- anclas


def test_quien_autoriza_la_restauracion_esta_enumerado() -> None:
    """Una superficie nueva (por ejemplo una tool del agente) rompe esto hasta que se decida."""
    encontrados: dict[str, set[str]] = {}
    nombres = {
        "autorizar_restauracion",
        "restaurar_config_de_bodyslide_por_operador",
        "restaurar_config_de_bodyslide",
        "volver_a_la_config_anterior",
    }
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Name | ast.Attribute):
                nombre = nodo.id if isinstance(nodo, ast.Name) else nodo.attr
            elif isinstance(nodo, ast.Constant) and isinstance(nodo.value, str):
                nombre = nodo.value  # también ``getattr(ctx, "restaurar_config_de_bodyslide")``
            else:
                continue
            if nombre in nombres and archivo.name not in {"bodyslide_operador.py"}:
                encontrados.setdefault(nombre, set()).add(archivo.relative_to(RAIZ).as_posix())
    controlador = "sky_claw/app/gui/controllers/bodyslide_traba_controller.py"
    assert encontrados == {
        "autorizar_restauracion": {"sky_claw/local/tools/rollback_reconciler.py"},
        "restaurar_config_de_bodyslide_por_operador": {"sky_claw/app_context.py"},
        "restaurar_config_de_bodyslide": {controlador},
        "volver_a_la_config_anterior": {"sky_claw/app/gui/sky_claw_gui.py"},
    }


@contextlib.contextmanager
def _pestana(monkeypatch: pytest.MonkeyPatch) -> Iterator[Client]:
    """Una pestaña de NiceGUI sin navegador, para dibujar la vista real y tocar sus botones."""
    reset_store_for_tests()
    monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
    try:
        with Client(ui.page("/panel"), request=None) as cliente:
            yield cliente
        cliente.delete()
    finally:
        reset_store_for_tests()


def _botones(cliente: Client) -> dict[str, Any]:
    """Los botones dibujados, por el texto que lee el usuario."""

    def _textos(elemento: Any) -> Iterator[str]:
        for hijo in elemento.default_slot.children:
            if isinstance(hijo, ui.html):
                yield str(hijo.content)

    return {" ".join(_textos(e)): e for e in cliente.elements.values() if e.tag == "button"}


def _tocar(boton: Any) -> None:
    (oyente,) = boton._event_listeners.values()
    oyente.handler(None)


def _dibujar_traba(monkeypatch: pytest.MonkeyPatch, *, avisos: list[str], restaurable: bool) -> list[str]:
    llamadas: list[str] = []
    monkeypatch.setitem(fd._BODYSLIDE_CALLBACKS, "restaurar", lambda: llamadas.append("restaurar"))
    monkeypatch.setitem(fd._BODYSLIDE_CALLBACKS, "descartar_avisos", lambda: llamadas.append("descartar"))
    get_store().set(
        ctl.STORE_KEY_BODYSLIDE_TRABA, {"avisos": avisos, "pendientes": ["qué hacer"], "restaurable": restaurable}
    )
    fd._bodyslide_traba("")
    return llamadas


async def test_el_boton_no_hace_nada_hasta_que_el_usuario_confirma(monkeypatch: pytest.MonkeyPatch) -> None:
    with _pestana(monkeypatch) as cliente:
        llamadas = _dibujar_traba(monkeypatch, avisos=[], restaurable=True)
        assert set(_botones(cliente)) == {ctl.TEXTO_DEL_BOTON}

        _tocar(_botones(cliente)[ctl.TEXTO_DEL_BOTON])
        assert llamadas == [], "el botón del panel solo abre la confirmación"

        _tocar(_botones(cliente)["Cancelar"])
        assert llamadas == []

        _tocar(_botones(cliente)["Guardar copia y volver"])
        assert llamadas == ["restaurar"]


async def test_el_panel_dibuja_cada_boton_solo_cuando_sirve(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin salida desde acá queda el mensaje; «Entendido» cierra avisos, no lo que sigue trabado."""
    with _pestana(monkeypatch) as cliente:
        llamadas = _dibujar_traba(monkeypatch, avisos=["ya se resolvió"], restaurable=False)
        assert set(_botones(cliente)) == {"Entendido"}
        textos = [e.text for e in cliente.elements.values() if isinstance(e, ui.label)]
        assert textos == ["ya se resolvió", "qué hacer"]
        _tocar(_botones(cliente)["Entendido"])
        assert llamadas == ["descartar"]


def test_abrir_la_tarjeta_mira_si_hay_una_traba() -> None:
    """Si la página abriera la elección sin mirar, el usuario elegiría un preset para chocar recién al construir."""
    arbol = ast.parse((RAIZ / "sky_claw/app/gui/sky_claw_gui.py").read_text(encoding="utf-8"))
    (abrir,) = [n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "_abrir_bodyslide"]
    llamados = {n.func.id for n in ast.walk(abrir) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert {"mirar_traba", "run_eleccion_bodyslide"} <= llamados
    asignados = [
        ast.unparse(n.value)
        for n in ast.walk(arbol)
        if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "callbacks['on_bodyslide_abrir']"
    ]
    assert asignados == ["_abrir_bodyslide"]


def test_el_panel_y_la_pagina_cablean_el_boton() -> None:
    vista = (RAIZ / "sky_claw/app/gui/views/forge_dashboard.py").read_text(encoding="utf-8")
    pagina = (RAIZ / "sky_claw/app/gui/sky_claw_gui.py").read_text(encoding="utf-8")
    for clave in ("restaurar", "descartar_avisos"):
        assert f'_BODYSLIDE_CALLBACKS["{clave}"] = _cb(callbacks, "on_bodyslide_{clave}")' in vista
        assert f'_BODYSLIDE_CALLBACKS.get("{clave}")' in vista
        assert f'callbacks["on_bodyslide_{clave}"]' in pagina
    assert "store.subscribe(STORE_KEY_BODYSLIDE_TRABA, _bodyslide_eleccion_panel.refresh)" in pagina


def test_el_arranque_junta_los_avisos() -> None:
    fuente = (RAIZ / "sky_claw/app_context.py").read_text(encoding="utf-8")
    assert "avisos_de_publicaciones_recuperadas(resultado_publicacion.informes)" in fuente
