"""Consultar la tarjeta es barato; releer Skyrim entero solo pasa cuando alguien lo pide.

La copia pesa más de 15 GB y el Panel consulta la tarjeta cada vez que se dibuja. Acá se arma
un cofre real con los cinco pasos y se mira qué archivos abre cada consulta.
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import io
import os
import threading
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sky_claw.app import cofre
from sky_claw.app.comms.golden_master_hitl import ObjetivoTransicionGoldenMaster
from sky_claw.local.frozen_runtime import cofre_preparacion
from sky_claw.local.frozen_runtime.clones import cargar_runtime_clone_record
from sky_claw.local.frozen_runtime.effective_runtime import desired_runtime_from_storage
from sky_claw.local.frozen_runtime.state import save_frozen_runtime_state
from sky_claw.local.frozen_runtime.storage import active_state_path, generation_dir
from sky_claw.local.frozen_runtime.storage_models import (
    FrozenRuntimeState,
    GenerationVerificationResult,
    GenerationVerificationState,
)
from sky_claw.local.runtime_vault import inventory
from tests.test_cofre_preparacion import _PASOS, preparacion, propietario  # noqa: F401
from tests.test_frozen_runtime_p7_provisioning import parche_identidad  # noqa: F401

_JUEGO = "Skyrim.esm"


@pytest.fixture
def armado(preparacion, propietario, tmp_path, monkeypatch):  # noqa: F811
    """Cofre con su copia lista para jugar, sin sellar."""
    for paso in _PASOS:
        preparacion.ejecutar(preparacion.proponer(paso), propietario)
    copia = preparacion.clone_parent / preparacion.clone_id
    mo2 = tmp_path / "mo2"
    mo2.mkdir()
    (mo2 / "modorganizer.ini").write_text(f"[General]\ngamePath={copia.as_posix()}\n", encoding="utf-8")
    config = tmp_path / "config.toml"
    config.write_text(f'skyrim_path = "{copia.as_posix()}"\n', encoding="utf-8")
    objetivo = ObjetivoTransicionGoldenMaster(
        preparacion.storage_root, mo2, preparacion.clone_id, config_path=config, environ={}
    )
    monkeypatch.setattr(cofre, "_version_steam", lambda _: None)
    telegram = SimpleNamespace(
        cofre_disponible=True,
        tiene_solicitud_abierta=False,
        trabajando=False,
        desenlace_cofre="",
        solicitar_desde_cofre=AsyncMock(return_value="ok"),
    )
    controlador = cofre.ControladorCofre(lambda: objetivo, lambda: telegram, lambda: preparacion)
    return SimpleNamespace(objetivo=objetivo, controlador=controlador, telegram=telegram, preparacion=preparacion)


def _registro(armado):
    registro = cargar_runtime_clone_record(armado.objetivo.storage_root, armado.objetivo.clone_id)
    assert registro is not None
    return registro


def _sellar(armado) -> None:
    save_frozen_runtime_state(
        active_state_path(armado.objetivo.storage_root),
        FrozenRuntimeState(
            schema_version=2,
            desired_active_generation=_registro(armado).source_generation_id,
            desired_clone_id=armado.objetivo.clone_id,
            updated_at_ns=200,
        ),
    )


def _archivo_guardado(armado) -> Path:
    raiz = generation_dir(armado.objetivo.storage_root, _registro(armado).source_generation_id)
    (archivo,) = raiz.rglob(_JUEGO)
    return archivo


@pytest.fixture
def juego_leido(monkeypatch):
    """Veces que se abrió un archivo del juego que solo toca una relectura completa."""
    abiertos: list[str] = []
    abrir = io.open

    def espiar(ruta, *args, **kwargs):
        if isinstance(ruta, (str, bytes, os.PathLike)) and os.path.basename(os.fsdecode(ruta)) == _JUEGO:
            abiertos.append(os.fsdecode(ruta))
        return abrir(ruta, *args, **kwargs)

    monkeypatch.setattr(io, "open", espiar)
    monkeypatch.setattr(builtins, "open", espiar)
    return abiertos


@pytest.mark.parametrize("sellado", [False, True])
async def test_consultar_no_relee_skyrim_y_verificar_si(armado, juego_leido, sellado):
    if sellado:
        _sellar(armado)
    controlador = armado.controlador

    for _ in range(3):
        visual = await controlador.estado()
    assert juego_leido == []
    assert visual.version_cofre
    assert "verificar" in visual.acciones
    assert ("sellar" in visual.acciones) is not sellado
    assert "sin revisar" in visual.revision

    mensaje = await controlador.solicitar("verificar")
    assert juego_leido, "verificar tiene que releer el juego completo"
    assert "intacto" in mensaje
    armado.telegram.solicitar_desde_cofre.assert_not_awaited()

    juego_leido.clear()
    assert "revisado completo" in (await controlador.estado()).revision
    assert juego_leido == []


@pytest.mark.parametrize("sellado", [False, True])
async def test_un_dano_encontrado_sigue_a_la_vista_hasta_otra_revision(armado, sellado):
    if sellado:
        _sellar(armado)
    controlador = armado.controlador
    archivo = _archivo_guardado(armado)
    original = archivo.read_bytes()
    archivo.chmod(0o644)
    archivo.write_bytes(original[::-1])

    assert "distintos" in await controlador.solicitar("verificar")
    for _ in range(2):
        visual = await controlador.estado()
        assert visual.estado == "La copia necesita revisión"
        assert visual.acciones == ("verificar",)
        assert visual.version_cofre is None
        assert "distintos" in visual.revision

    archivo.write_bytes(original)
    assert "intacto" in await controlador.solicitar("verificar")
    assert (await controlador.estado()).version_cofre


async def test_una_revision_sin_conclusion_no_cambia_lo_que_ya_se_sabia(armado, monkeypatch):
    controlador = armado.controlador
    await controlador.solicitar("verificar")
    antes = await controlador.estado()
    monkeypatch.setattr(
        cofre,
        "verificar_runtime_clone",
        lambda *args, **kwargs: GenerationVerificationResult(
            state=GenerationVerificationState.INDETERMINATE, message="disco ocupado"
        ),
    )

    assert "No se pudo terminar" in await controlador.solicitar("verificar")
    assert await controlador.estado() == antes


async def test_verificar_no_necesita_telegram(armado):
    controlador = cofre.ControladorCofre(lambda: armado.objetivo, lambda: None, lambda: armado.preparacion)

    assert set((await controlador.estado()).acciones) == {"verificar"}
    assert "intacto" in await controlador.solicitar("verificar")

    archivo = _archivo_guardado(armado)
    archivo.chmod(0o644)
    archivo.write_bytes(archivo.read_bytes()[::-1])
    await controlador.solicitar("verificar")
    assert "distintos" in (await controlador.estado()).revision, "el aviso de Telegram no puede tapar el daño"


async def test_mientras_revisa_no_ofrece_otra_accion(armado, monkeypatch):
    controlador = armado.controlador
    empezo, seguir = threading.Event(), threading.Event()
    revisar = cofre._revisar_copia

    def esperar(objetivo):
        empezo.set()
        assert seguir.wait(10)
        return revisar(objetivo)

    monkeypatch.setattr(cofre, "_revisar_copia", esperar)
    pendiente = asyncio.create_task(controlador.solicitar("verificar"))
    assert await asyncio.to_thread(empezo.wait, 10)
    visual = await controlador.estado()
    assert not {"verificar", "sellar", "preparar"} & set(visual.acciones)
    assert "Se está revisando" in visual.detalle
    seguir.set()
    assert "intacto" in await pendiente
    assert "sellar" in (await controlador.estado()).acciones


@pytest.mark.parametrize("accion", ["verificar", "sellar", "preparar"])
async def test_cerrar_la_app_no_espera_una_comprobacion_larga(armado, monkeypatch, accion):
    """Un hilo común se espera al salir: el proceso quedaría vivo, sin ventana, hasta terminar."""
    hilos: list[bool] = []

    def anotar(resultado):
        def trabajo(*args, **kwargs):
            hilos.append(threading.current_thread().daemon)
            return resultado

        return trabajo

    monkeypatch.setattr(cofre, "_revisar_copia", anotar(cofre._Revision("skyrim-protegido", True, "hoy")))
    monkeypatch.setattr(cofre, "derivar_evidencia_transicion", anotar(None))
    preparacion = SimpleNamespace(  # noqa: F811
        siguiente_paso=lambda: "A3",
        proponer=anotar(SimpleNamespace(resumen="Comprobar")),
        ejecutar=lambda *args: None,
    )
    if accion == "preparar":
        monkeypatch.setattr(cofre, "_version_copia", lambda *args: None)
    controlador = cofre.ControladorCofre(lambda: armado.objetivo, lambda: armado.telegram, lambda: preparacion)

    await controlador.solicitar(accion)

    assert hilos == [True]


def test_leer_sin_contenido_coincide_con_el_motor_cuando_la_copia_esta_sana(armado):
    raiz = armado.objetivo.storage_root
    assert desired_runtime_from_storage(raiz, verificar_contenido=False) == desired_runtime_from_storage(raiz)
    _sellar(armado)
    rapido = desired_runtime_from_storage(raiz, verificar_contenido=False)
    assert rapido.clone_root is not None
    assert rapido == desired_runtime_from_storage(raiz)

    archivo = _archivo_guardado(armado)
    archivo.chmod(0o644)
    archivo.write_bytes(archivo.read_bytes()[::-1])
    assert desired_runtime_from_storage(raiz).clone_root is None


def test_solo_la_tarjeta_lee_la_autoridad_sin_verificar_el_contenido():
    """Quien cambia el arranque de MO2 usa siempre la lectura completa."""
    raiz = Path(__file__).resolve().parents[1]
    completas, rapidas = set(), set()
    for carpeta in ("sky_claw", "scripts"):
        for archivo in (raiz / carpeta).rglob("*.py"):
            codigo = archivo.read_text(encoding="utf-8-sig")
            if "desired_runtime_from_storage" not in codigo:
                continue
            for nodo in ast.walk(ast.parse(codigo)):
                if not isinstance(nodo, ast.Call):
                    continue
                nombre = nodo.func.id if isinstance(nodo.func, ast.Name) else getattr(nodo.func, "attr", "")
                if nombre == "desired_runtime_from_storage":
                    destino = rapidas if nodo.keywords or len(nodo.args) != 1 else completas
                    destino.add(archivo.relative_to(raiz).as_posix())

    assert rapidas == {"sky_claw/app/cofre.py"}
    assert completas == {
        "scripts/p7_readonly_inspection.py",
        "sky_claw/local/frozen_runtime/autorizacion_hitl_transicion.py",
        "sky_claw/local/frozen_runtime/pending_reconciliation.py",
        "sky_claw/local/frozen_runtime/runtime_clone_binder.py",
    }


@pytest.mark.parametrize(
    ("falla", "estado", "texto"),
    [
        (
            cofre_preparacion.CopiaInterrumpidaError((Path("D:/Cofre/a medias"),)),
            "Copia interrumpida",
            str(Path("D:/Cofre/a medias")),
        ),
        (cofre_preparacion.CopiaEnCursoError("copiando"), "Copiando Skyrim", "No cierres Sky-Claw"),
    ],
)
async def test_la_tarjeta_distingue_una_copia_cortada_de_una_en_curso(armado, monkeypatch, falla, estado, texto):
    def siguiente_paso(_self):
        raise falla

    monkeypatch.setattr(cofre, "_version_copia", lambda *_: None)
    monkeypatch.setattr(cofre_preparacion.CofrePreparacion, "siguiente_paso", siguiente_paso)

    visual = await armado.controlador.estado()

    assert visual.estado == estado
    assert texto in visual.detalle
    assert "preparar" not in visual.acciones


async def test_una_consulta_que_se_cruza_con_una_revision_no_muestra_el_resultado_viejo(armado, monkeypatch):
    controlador = armado.controlador
    archivo = _archivo_guardado(armado)
    archivo.chmod(0o644)
    archivo.write_bytes(archivo.read_bytes()[::-1])
    leer = cofre._estado_en_disco
    leido, seguir = threading.Event(), threading.Event()

    def leer_y_demorar_la_primera(*args):
        estado = leer(*args)
        if not leido.is_set():
            leido.set()
            assert seguir.wait(10)
        return estado

    monkeypatch.setattr(cofre, "_estado_en_disco", leer_y_demorar_la_primera)
    consulta = asyncio.create_task(controlador.estado())
    try:
        assert await asyncio.to_thread(leido.wait, 10)
        assert "distintos" in await controlador.solicitar("verificar")
    finally:
        seguir.set()

    visual = await consulta
    assert visual.estado == "La copia necesita revisión"
    assert visual.acciones == ("verificar",)


@pytest.mark.parametrize("sellado", [False, True])
@pytest.mark.parametrize("falla", ["sin_lanzador", "otro_skse"])
async def test_una_copia_para_jugar_danada_se_puede_verificar_y_no_sellar(armado, monkeypatch, sellado, falla):
    if sellado:
        _sellar(armado)
    controlador = armado.controlador
    lanzador = Path(_registro(armado).root_path) / "skse64_loader.exe"
    original = lanzador.read_bytes()
    lanzador.chmod(0o644)
    if falla == "sin_lanzador":
        lanzador.unlink()
    else:
        lanzador.write_bytes(original + b"x")

    visual = await controlador.estado()
    assert visual.estado == "La copia necesita revisión"
    assert visual.acciones == ("verificar",)
    assert "distintos" in await controlador.solicitar("verificar")

    lanzador.write_bytes(original)
    assert "intacto" in await controlador.solicitar("verificar")
    assert (await controlador.estado()).version_cofre


async def test_un_paso_aprobado_que_sigue_trabajando_no_deja_tocar_nada(armado):
    """Prueba real 2026-12-24: al aprobar ya no hay solicitud abierta y la tarjeta ofrecía el paso siguiente."""
    armado.telegram.trabajando = True
    visual = await armado.controlador.estado()
    assert not {"verificar", "sellar", "preparar"} & set(visual.acciones)
    assert visual.en_curso
    assert "trabajando" in visual.detalle
    await armado.controlador.solicitar("sellar")
    armado.telegram.solicitar_desde_cofre.assert_not_awaited()

    armado.telegram.trabajando = False
    armado.telegram.desenlace_cofre = "Paso completado."
    visual = await armado.controlador.estado()
    assert "sellar" in visual.acciones
    assert not visual.en_curso
    assert visual.aviso == "Paso completado."


async def test_una_solicitud_abierta_se_sigue_consultando(armado):
    armado.telegram.tiene_solicitud_abierta = True
    assert (await armado.controlador.estado()).en_curso


@pytest.mark.parametrize("paso", ["A4a", "A4b"])
def test_copiar_skyrim_lee_cada_carpeta_una_vez_antes_de_copiar(preparacion, propietario, monkeypatch, paso):  # noqa: F811
    """Con la referencia A4a leía el origen 3 veces y A4b el cofre 4 veces por aprobación."""
    monkeypatch.setattr(inventory, "_MARGEN_MTIME_NS", 0)
    for anterior in _PASOS[: _PASOS.index(paso)]:
        preparacion.ejecutar(preparacion.proponer(anterior), propietario)
    propuesta = preparacion.proponer(paso)
    leidos: Counter[str] = Counter()
    digest = inventory._digest_estable
    monkeypatch.setattr(
        inventory, "_digest_estable", lambda ruta, sello: leidos.update([str(ruta)]) or digest(ruta, sello)
    )
    preparacion.ejecutar(propuesta, propietario)

    juego = {ruta: veces for ruta, veces in leidos.items() if ruta.endswith(_JUEGO)}
    assert juego
    assert set(juego.values()) == {1}, juego


@pytest.mark.parametrize("lectura", ["estado", "configurar", "solicitar"])
async def test_lectura_trabada_no_retiene_el_proceso_ni_encola_otra_consulta(monkeypatch, lectura):
    loop = asyncio.get_running_loop()
    inicio = asyncio.Event()
    liberar = threading.Event()
    hilos = []
    estado = cofre.EstadoCofre("Listo", acciones=("preparar",))

    def demorar(*args):
        hilos.append(threading.current_thread())
        loop.call_soon_threadsafe(inicio.set)
        assert liberar.wait(5)
        return estado if lectura == "estado" else None

    def leer(*args):
        return demorar() if lectura == "estado" and not hilos else estado

    monkeypatch.setattr(cofre, "_estado_en_disco", leer)
    monkeypatch.setattr(cofre, "_opciones_del_cofre", demorar)
    preparacion_simulada = SimpleNamespace(siguiente_paso=demorar)
    telegram = SimpleNamespace(
        cofre_disponible=True, trabajando=False, desenlace_cofre="", tiene_solicitud_abierta=False
    )
    objetivo = None if lectura == "configurar" else object()
    guardar = AsyncMock()
    tarjeta = cofre.ControladorCofre(
        lambda: objetivo, lambda: telegram, lambda: preparacion_simulada, configurar=guardar
    )
    if lectura == "configurar":
        trabajo = tarjeta.configurar(
            copia_skyrim="", carpeta_cofre="", carpeta_arranque="", carpeta_steam="", instancia_mo2=""
        )
    elif lectura == "solicitar":
        trabajo = tarjeta.solicitar("preparar")
    else:
        trabajo = tarjeta.estado()
    tarea = asyncio.create_task(trabajo)
    try:
        await asyncio.wait_for(inicio.wait(), 2)
        if lectura != "configurar":
            assert await asyncio.wait_for(tarjeta.estado(), 2) == estado
        assert hilos[0].daemon
    finally:
        tarea.cancel()
        liberar.set()
        with pytest.raises(asyncio.CancelledError):
            await tarea
        if hilos and hilos[0].daemon:
            await asyncio.to_thread(hilos[0].join, 2)
            assert not hilos[0].is_alive()
    guardar.assert_not_awaited()
