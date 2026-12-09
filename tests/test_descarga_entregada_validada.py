"""Descarga entregada y validada (rig MVP 2026-12-07, P9 y P14).

En el rig, una descarga aprobada con cuenta gratuita no llegó a instalarse:
- ``files/{id}.json`` de Nexus no trae md5, así que el archivo quedaba sin validar;
- el navegador lo bajó como ``Mod (1).zip`` y el fallback sólo buscaba el nombre exacto;
- ``download_mod`` descartaba la ruta y devolvía la carpeta de descargas como si fuera el resultado.

Ahora la validación consulta ``md5_search`` (anda con cuenta gratuita), el fallback acepta la copia numerada del
navegador y la ruta real queda en ``task_log`` (pantalla Descargas).
"""

from __future__ import annotations

import ast
import json
import pathlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.scraper.nexus_downloader import (
    SIN_VALIDAR,
    VALIDADO_MD5_NEXUS,
    VALIDADO_MD5_SEARCH,
    ArchivoNoCorrespondeError,
    DescargaEntregada,
    DownloadError,
    HashValidationError,
    _candidatas_del_navegador,
    _should_retry_nexus,
)
from tests.test_nexus_downloader import (
    _make_aiohttp_response,
    _make_downloader,
    _make_file_info,
    _make_session,
    _md5_of,
)

_CONTENIDO = b"zip bajado de Nexus"


def _respuesta_md5_search(mod_id: int = 100, file_id: int = 200) -> MagicMock:
    return _make_aiohttp_response(json_data=[{"mod": {"mod_id": mod_id}, "file_details": {"file_id": file_id}}])


def _info_manual(**kwargs: Any) -> Any:
    valores = {"file_name": "Mod.zip", "size_bytes": len(_CONTENIDO), "md5": "", "download_url": "FREE_FALLBACK"}
    valores.update(kwargs)
    return _make_file_info(**valores)


@pytest.fixture
def sin_navegador(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("webbrowser.open", lambda *_a, **_k: True)


# ── md5_search decide si el archivo es el pedido ──────────────────────────────


async def test_sin_md5_de_nexus_el_archivo_se_valida_con_md5_search(
    tmp_path: pathlib.Path, sin_navegador: None
) -> None:
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    (descargador.staging_dir / "Mod.zip").write_bytes(_CONTENIDO)
    sesion = _make_session(_respuesta_md5_search())

    entregada = await descargador._handle_manual_fallback(
        _info_manual(), descargador.staging_dir / "Mod.zip", None, session=sesion
    )

    assert entregada == DescargaEntregada(descargador.staging_dir / "Mod.zip", VALIDADO_MD5_SEARCH)
    assert entregada.validada
    url = sesion.request.await_args.args[1]
    assert url.endswith(f"/mods/md5_search/{_md5_of(_CONTENIDO)}.json")


@pytest.mark.parametrize(
    "respuesta",
    [
        pytest.param(lambda: _make_aiohttp_response(status=404), id="nexus-no-conoce-el-md5"),
        pytest.param(lambda: _respuesta_md5_search(file_id=999), id="es-otro-archivo-del-mod"),
        pytest.param(lambda: _respuesta_md5_search(mod_id=7), id="es-de-otro-mod"),
    ],
)
async def test_si_md5_search_no_lo_confirma_se_descarta(
    tmp_path: pathlib.Path, sin_navegador: None, respuesta: Any
) -> None:
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    (descargador.staging_dir / "Mod.zip").write_bytes(_CONTENIDO)

    with pytest.raises(ArchivoNoCorrespondeError, match="md5_search"):
        await descargador._handle_manual_fallback(
            _info_manual(), descargador.staging_dir / "Mod.zip", None, session=_make_session(respuesta())
        )

    assert list(descargador.staging_dir.iterdir()) == []


@pytest.mark.parametrize(
    "respuesta",
    [
        pytest.param(lambda: _make_aiohttp_response(status=503), id="nexus-caido"),
        pytest.param(lambda: _make_aiohttp_response(status=429), id="limite-de-la-api"),
        pytest.param(lambda: _make_aiohttp_response(json_data={"raro": True}), id="respuesta-sin-forma"),
        pytest.param(None, id="sin-red"),
    ],
)
async def test_si_nexus_no_responde_el_archivo_queda_sin_validar(
    tmp_path: pathlib.Path, sin_navegador: None, respuesta: Any
) -> None:
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    (descargador.staging_dir / "Mod.zip").write_bytes(_CONTENIDO)
    sesion = _make_session() if respuesta is None else _make_session(respuesta())
    if respuesta is None:
        sesion.request = AsyncMock(side_effect=OSError("sin red"))

    entregada = await descargador._handle_manual_fallback(
        _info_manual(), descargador.staging_dir / "Mod.zip", None, session=sesion
    )

    assert entregada.validacion == SIN_VALIDAR
    assert not entregada.validada
    assert entregada.ruta.read_bytes() == _CONTENIDO


async def test_con_md5_de_nexus_no_se_consulta_md5_search(tmp_path: pathlib.Path, sin_navegador: None) -> None:
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    (descargador.staging_dir / "Mod.zip").write_bytes(_CONTENIDO)
    sesion = _make_session()

    entregada = await descargador._handle_manual_fallback(
        _info_manual(md5=_md5_of(_CONTENIDO)), descargador.staging_dir / "Mod.zip", None, session=sesion
    )

    assert entregada.validacion == VALIDADO_MD5_NEXUS
    sesion.request.assert_not_awaited()


# ── Hermano: el camino premium usa la misma primitiva ─────────────────────────


async def test_premium_sin_md5_se_valida_con_md5_search(tmp_path: pathlib.Path) -> None:
    descargador = _make_downloader(tmp_path)
    info = _make_file_info(file_name="Mod.zip", size_bytes=len(_CONTENIDO), md5="")
    sesion = _make_session(_make_aiohttp_response(content=_CONTENIDO), _respuesta_md5_search())

    entregada = await descargador.descargar(info, sesion)

    assert entregada == DescargaEntregada(descargador.staging_dir / "Mod.zip", VALIDADO_MD5_SEARCH)


async def test_premium_que_no_corresponde_no_se_publica_ni_se_reintenta(tmp_path: pathlib.Path) -> None:
    descargador = _make_downloader(tmp_path)
    info = _make_file_info(file_name="Mod.zip", size_bytes=len(_CONTENIDO), md5="")
    sesion = _make_session(_make_aiohttp_response(content=_CONTENIDO), _make_aiohttp_response(status=404))

    with pytest.raises(ArchivoNoCorrespondeError):
        await descargador.descargar(info, sesion)

    assert sesion.request.await_count == 2  # una bajada y una consulta: bajar de nuevo da el mismo MD5
    assert list(descargador.staging_dir.iterdir()) == []
    assert _should_retry_nexus(ArchivoNoCorrespondeError("x")) is False


async def test_download_sigue_devolviendo_la_ruta(tmp_path: pathlib.Path) -> None:
    """Los llamadores de ``download`` (instaladores, sync) no cambian: reciben la ruta."""
    descargador = _make_downloader(tmp_path)
    info = _make_file_info(file_name="Mod.zip", size_bytes=len(_CONTENIDO), md5=_md5_of(_CONTENIDO))

    ruta = await descargador.download(info, _make_session(_make_aiohttp_response(content=_CONTENIDO)))

    assert ruta == descargador.staging_dir / "Mod.zip"


# ── La copia numerada del navegador ───────────────────────────────────────────


@pytest.mark.parametrize("nombre", ["Mod (1).zip", "Mod(1).zip", "Mod (12).zip"])
async def test_la_copia_numerada_del_navegador_toma_el_nombre_canonico(
    tmp_path: pathlib.Path, sin_navegador: None, nombre: str
) -> None:
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    (descargador.staging_dir / nombre).write_bytes(_CONTENIDO)

    entregada = await descargador._handle_manual_fallback(
        _info_manual(), descargador.staging_dir / "Mod.zip", None, session=_make_session(_respuesta_md5_search())
    )

    assert entregada == DescargaEntregada(descargador.staging_dir / "Mod.zip", VALIDADO_MD5_SEARCH)
    assert sorted(p.name for p in descargador.staging_dir.iterdir()) == ["Mod.zip"]


@pytest.mark.parametrize(
    ("en_legacy", "nombre"),
    [
        pytest.param(False, "Mod.zip", id="exacto-en-descargas"),
        pytest.param(False, "Mod (1).zip", id="copia-en-descargas"),
        pytest.param(True, "Mod.zip", id="exacto-en-legacy"),
        pytest.param(True, "Mod (1).zip", id="copia-en-legacy"),
    ],
)
@pytest.mark.parametrize(
    ("md5", "respuesta", "error"),
    [
        pytest.param("", lambda: _respuesta_md5_search(file_id=999), ArchivoNoCorrespondeError, id="md5_search"),
        pytest.param("0" * 32, lambda: _respuesta_md5_search(), HashValidationError, id="md5-de-nexus"),
    ],
)
async def test_el_archivo_rechazado_se_borra_en_toda_carpeta(
    tmp_path: pathlib.Path,
    sin_navegador: None,
    en_legacy: bool,
    nombre: str,
    md5: str,
    respuesta: Any,
    error: type[Exception],
) -> None:
    """Review #1136: cualquiera sea la carpeta y el nombre, un archivo rechazado no sobrevive. Si sobrevivía en la
    carpeta legacy, cada reintento lo volvía a encontrar y fallaba igual, aunque el mensaje dijera «se descartó»."""
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    carpeta = descargador.staging_dir.parent / "downloads" if en_legacy else descargador.staging_dir
    assert carpeta in descargador._carpetas_del_fallback()
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / nombre).write_bytes(_CONTENIDO)

    with pytest.raises(error):
        await descargador._handle_manual_fallback(
            _info_manual(md5=md5),
            descargador.staging_dir / "Mod.zip",
            None,
            session=_make_session(respuesta()),
        )

    for directorio in (d for d in descargador._carpetas_del_fallback() if d.is_dir()):
        assert list(directorio.iterdir()) == [], directorio


async def test_dos_copias_posibles_no_se_elige_ninguna(tmp_path: pathlib.Path, sin_navegador: None) -> None:
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    for nombre in ("Mod (1).zip", "Mod (2).zip"):
        (descargador.staging_dir / nombre).write_bytes(_CONTENIDO)

    with pytest.raises(DownloadError, match="más de un archivo"):
        await descargador._handle_manual_fallback(
            _info_manual(), descargador.staging_dir / "Mod.zip", None, session=_make_session()
        )

    assert sorted(p.name for p in descargador.staging_dir.iterdir()) == ["Mod (1).zip", "Mod (2).zip"]


@pytest.mark.parametrize("copia", ["Mod (1).zip", "legado"])
async def test_el_exacto_y_una_copia_juntos_son_ambiguos(
    tmp_path: pathlib.Path, sin_navegador: None, copia: str
) -> None:
    """Review #1136: si el exacto es viejo y el navegador guardó el nuevo como «(1)», no se elige el exacto a ciegas."""
    descargador = _make_downloader(tmp_path)
    descargador.staging_dir.mkdir(parents=True)
    (descargador.staging_dir / "Mod.zip").write_bytes(_CONTENIDO)
    if copia == "legado":
        legado = descargador._carpetas_del_fallback()[-1]
        assert legado != descargador.staging_dir
        legado.mkdir(parents=True, exist_ok=True)
        (legado / "Mod.zip").write_bytes(_CONTENIDO)
    else:
        (descargador.staging_dir / copia).write_bytes(_CONTENIDO)
    sesion = _make_session(_respuesta_md5_search())

    with pytest.raises(DownloadError, match="más de un archivo"):
        await descargador._handle_manual_fallback(
            _info_manual(), descargador.staging_dir / "Mod.zip", None, session=sesion
        )


def test_la_pagina_de_archivo_es_la_de_nexus(tmp_path: pathlib.Path) -> None:
    pagina = _make_downloader(tmp_path).pagina_de_archivo(_info_manual())
    assert pagina.startswith("https://www.nexusmods.com/skyrimspecialedition/mods/100?tab=files")
    assert "file_id=200" in pagina


def test_solo_cuentan_las_copias_del_mismo_archivo(tmp_path: pathlib.Path) -> None:
    for nombre in (
        "Mod.zip",
        "Mod (1).zip",
        "Mod(2).zip",
        "Mod (1).7z",  # otra extensión
        "OtroMod (1).zip",  # otro archivo
        "Mod (1).zip.part",  # nuestra descarga a medias
        "Mod (1).zip.crdownload",  # la del navegador a medias
        "Mod (x).zip",
        "Mod (1234).zip",
    ):
        (tmp_path / nombre).write_bytes(b"x")

    assert [p.name for p in _candidatas_del_navegador(tmp_path, "Mod.zip")] == [
        "Mod (1).zip",
        "Mod(2).zip",
        "Mod.zip",
    ]


def test_un_nombre_que_ya_termina_en_numero_entre_parentesis(tmp_path: pathlib.Path) -> None:
    for nombre in ("Mod (2).zip", "Mod (2) (1).zip", "Mod (3).zip"):
        (tmp_path / nombre).write_bytes(b"x")

    assert [p.name for p in _candidatas_del_navegador(tmp_path, "Mod (2).zip")] == ["Mod (2) (1).zip", "Mod (2).zip"]


# ── download_mod: resultado honesto y registro en Descargas ───────────────────


def _descargador_simulado(staging: pathlib.Path, download_url: str) -> MagicMock:
    descargador = MagicMock()
    descargador.staging_dir = staging
    descargador.get_file_info = AsyncMock(return_value=_info_manual(download_url=download_url))
    descargador.descargar = AsyncMock(return_value=DescargaEntregada(staging / "Mod.zip", VALIDADO_MD5_SEARCH))
    descargador.pagina_de_archivo = MagicMock(return_value="https://www.nexusmods.com/skyrimspecialedition/mods/100")
    return descargador


def _hitl_que_aprueba() -> MagicMock:
    from sky_claw.app.security.hitl import Decision

    hitl = MagicMock()
    hitl.request_approval = AsyncMock(return_value=Decision.APPROVED)
    return hitl


@pytest.mark.parametrize(
    ("download_url", "manual"),
    [("FREE_FALLBACK", True), ("https://premium-files.nexusmods.com/Mod.zip", False)],
)
async def test_download_mod_no_presenta_la_carpeta_como_resultado(
    tmp_path: pathlib.Path, download_url: str, manual: bool
) -> None:
    from sky_claw.app.agent.tools.nexus_tools import download_mod, fila_de_descarga_entregada

    descargador = _descargador_simulado(tmp_path / "downloads", download_url)
    hitl = _hitl_que_aprueba()
    cola = MagicMock()

    salida = json.loads(
        await download_mod(descargador, hitl, cola, 100, 200, session=MagicMock(closed=False), gateway=MagicMock())
    )

    assert salida["status"] == "enqueued"
    assert salida["success"] is True
    assert "staging_dir" not in salida
    assert salida["destino_previsto"] == str(tmp_path / "downloads" / "Mod.zip")
    assert salida["descarga_manual"] is manual
    assert "Descargas" in salida["estado"] and "no está instalado" in salida["estado"]
    detalle = hitl.request_approval.await_args.kwargs["detail"]
    assert "FREE_FALLBACK" not in detalle
    assert (str(tmp_path / "downloads") in detalle) is manual
    # Review #1136: el centinela tampoco va en el campo URL que dibuja la GUI.
    url = hitl.request_approval.await_args.kwargs["url"]
    assert url == ("https://www.nexusmods.com/skyrimspecialedition/mods/100" if manual else download_url)
    assert cola.enqueue_download.call_args.kwargs["al_completar"] is fila_de_descarga_entregada
    cola.enqueue_download.call_args.args[0].close()


async def test_la_descarga_terminada_deja_su_ruta_en_descargas(tmp_path: pathlib.Path) -> None:
    from sky_claw.app.agent.tools.nexus_tools import download_mod

    descargador = _descargador_simulado(tmp_path / "downloads", "FREE_FALLBACK")
    cola = MagicMock()
    await download_mod(
        descargador, _hitl_que_aprueba(), cola, 100, 200, session=MagicMock(closed=False), gateway=MagicMock()
    )
    corrutina = cola.enqueue_download.call_args.args[0]
    al_completar = cola.enqueue_download.call_args.kwargs["al_completar"]

    sesion = MagicMock()
    sesion.__aenter__ = AsyncMock(return_value=sesion)
    sesion.__aexit__ = AsyncMock(return_value=False)
    with patch("sky_claw.app.agent.tools.nexus_tools.aiohttp.ClientSession", return_value=sesion):
        resultado = await corrutina

    assert al_completar(resultado) == (
        "success",
        f"Descargado y validado (md5_search): {tmp_path / 'downloads' / 'Mod.zip'}",
    )


def test_la_fila_de_una_descarga_sin_validar_lo_dice() -> None:
    from sky_claw.app.agent.tools.nexus_tools import fila_de_descarga_entregada

    ruta = pathlib.Path("G:/MO2/downloads/Mod.zip")
    assert fila_de_descarga_entregada(DescargaEntregada(ruta, SIN_VALIDAR)) == (
        "unvalidated",
        f"Descargado SIN VALIDAR (Nexus no pudo confirmar el archivo): {ruta}",
    )
    assert fila_de_descarga_entregada(None) is None


async def test_la_cola_registra_la_descarga_completada(tmp_path: pathlib.Path) -> None:
    import asyncio

    from sky_claw.app.orchestrator.sync_engine import SyncEngine

    motor = SyncEngine.__new__(SyncEngine)
    motor._download_semaphore = asyncio.Semaphore(1)
    motor._download_tasks = set()
    motor._registry = MagicMock()
    motor._registry.log_tasks_batch = AsyncMock()

    async def _baja() -> str:
        return "hecho"

    await motor.enqueue_download(_baja(), context="x", al_completar=lambda r: ("success", f"detalle {r}"))

    motor._registry.log_tasks_batch.assert_awaited_once_with([(None, "download_mod", "success", "detalle hecho")])


async def test_si_describir_la_descarga_falla_igual_queda_como_completada() -> None:
    """Review #1136: un fallo de ``al_completar`` no convierte una descarga terminada en fallida."""
    import asyncio

    from sky_claw.app.orchestrator.sync_engine import SyncEngine

    motor = SyncEngine.__new__(SyncEngine)
    motor._download_semaphore = asyncio.Semaphore(1)
    motor._download_tasks = set()
    motor._registry = MagicMock()
    motor._registry.log_tasks_batch = AsyncMock()

    async def _baja() -> str:
        return "hecho"

    def _roto(_resultado: object) -> tuple[str, str]:
        raise KeyError("forma inesperada")

    await motor.enqueue_download(_baja(), context="nexus_id=1", al_completar=_roto)

    ((filas,),) = [c.args for c in motor._registry.log_tasks_batch.await_args_list]
    assert [(estado, accion) for _, accion, estado, _ in filas] == [("success", "download_mod")]


def test_sin_gateway_la_descarga_encolada_queda_como_fallida() -> None:
    """Review #1136: ``_do_download`` sin gateway lanza (la cola lo registra «failed») en vez de devolver None y perderse."""
    from sky_claw.app.agent.tools import nexus_tools

    fuente = pathlib.Path(nexus_tools.__file__).read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    do_download = next(n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_do_download")
    sin_gateway = next(
        n
        for n in ast.walk(do_download)
        if isinstance(n, ast.If) and isinstance(n.test, ast.Compare) and "_gateway" in ast.unparse(n.test)
    )
    assert any(isinstance(n, ast.Raise) for n in sin_gateway.body), "sin gateway tiene que lanzar, no devolver None"


# ── Ancla: toda descarga encolada registra su resultado ───────────────────────


def test_todo_llamador_de_enqueue_download_pasa_al_completar() -> None:
    """Hoy el único productor es ``download_mod``. Uno nuevo sin ``al_completar`` dejaría una descarga terminada
    sin rastro en Descargas (el defecto de P9): el ancla lo enumera por AST sobre todo ``sky_claw/``."""
    raiz = pathlib.Path(__file__).resolve().parents[1] / "sky_claw"
    llamadas: list[tuple[str, bool]] = []
    for archivo in sorted(raiz.rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if (
                isinstance(nodo, ast.Call)
                and isinstance(nodo.func, ast.Attribute)
                and nodo.func.attr == "enqueue_download"
            ):
                llamadas.append(
                    (archivo.relative_to(raiz.parent).as_posix(), any(k.arg == "al_completar" for k in nodo.keywords))
                )

    assert llamadas == [("sky_claw/app/agent/tools/nexus_tools.py", True)]
