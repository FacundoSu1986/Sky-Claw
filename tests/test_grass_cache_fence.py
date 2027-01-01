"""Tests del fence por recurso (I1/I6/I7) — Fase F."""

from __future__ import annotations

import json
import multiprocessing
import os
import pathlib
import re
from typing import Any

import psutil
import pytest

from sky_claw.local.tools.grass_cache_fence import (
    FenceCorruptoError,
    FenceProceso,
    FenceScope,
    adquirir_fence,
    bloqueo_por_fence_scope,
    leer_fence,
    liberar_fence_scope,
    ruta_de_recurso,
)
from sky_claw.local.tools.grass_cache_safety import GrassCacheSafetyError


def _scope(tmp_path: pathlib.Path, *, juego: str = "game", cache: str = "overwrite/Grass") -> FenceScope:
    raiz = tmp_path / "entorno"
    return FenceScope.desde_config(
        game_path=raiz / juego,
        overwrite_grass_dir=raiz / cache,
    )


def _adquirir(tmp_path: pathlib.Path, scope: FenceScope, run_id: str = "run-1", intento: int = 0):
    return adquirir_fence(
        tmp_path / "estado",
        scope,
        run_id=run_id,
        intento=intento,
        lanzamiento="solicitado",
        pid=None,
        create_time=None,
        modo="new",
        creado="2026-11-26T00:00:00",
    )


def _competir_por_fence(raiz: pathlib.Path, scope: FenceScope, run_id: str, barrera: Any, resultados: Any) -> None:
    barrera.wait(timeout=20)
    resultados.put((run_id, _adquirir(raiz, scope, run_id=run_id).ok))


@pytest.mark.parametrize("recurso", ["cache", "mods"])
def test_p1_un_solo_ganador_entre_dos_procesos_con_un_recurso_compartido(tmp_path: pathlib.Path, recurso: str) -> None:
    context = multiprocessing.get_context("spawn")
    barrera = context.Barrier(2)
    resultados = context.Queue()
    scopes = {
        nombre: FenceScope.desde_config(
            game_path=tmp_path / nombre / "game",
            overwrite_grass_dir=tmp_path / ("compartido" if recurso == "cache" else nombre) / "grass",
            rutas_mo2=(tmp_path / ("compartido" if recurso == "mods" else nombre) / "mods",),
        )
        for nombre in ("a", "b")
    }
    procesos = [
        context.Process(target=_competir_por_fence, args=(tmp_path, scope, nombre, barrera, resultados))
        for nombre, scope in scopes.items()
    ]
    try:
        for proceso in procesos:
            proceso.start()
        respuestas = dict(resultados.get(timeout=25) for _ in procesos)
        for proceso in procesos:
            proceso.join(timeout=5)
            assert proceso.exitcode == 0
        ganadores = [nombre for nombre, ok in respuestas.items() if ok]
        assert len(ganadores) == 1
        ganador = ganadores[0]
        marcadores = {ruta.name: leer_fence(ruta) for ruta in (tmp_path / "estado" / "fence").glob("*.json")}
        assert len(marcadores) == len(scopes[ganador].recursos())
        assert all(marca is not None and marca.run_id == ganador for marca in marcadores.values())
    finally:
        for proceso in procesos:
            if proceso.is_alive():
                proceso.terminate()
                proceso.join(timeout=5)
        resultados.close()


def test_scope_cubre_juego_cache_y_mo2(tmp_path: pathlib.Path) -> None:
    """I1: el scope protege los tres recursos reales (incluida la raíz MO2 del perfil temporal)."""
    scope = _scope(tmp_path)

    recursos = [rid for rid, _ in scope.recursos()]

    assert any(r.startswith("game:") for r in recursos)
    assert any(r.startswith("cache:") for r in recursos)
    assert any(r.startswith("mo2:") for r in recursos), "el perfil temporal/mod de config comparten raíz MO2"


def test_adquisicion_exclusiva_no_sobrescribe_marcador_ajeno(tmp_path: pathlib.Path) -> None:
    """I6: si ya existe un marcador de otra corrida, se bloquea y no se sobrescribe."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok

    segunda = _adquirir(tmp_path, scope, run_id="run-2")

    assert segunda.ok is False
    # `segunda.recursos` está vacío cuando la adquisición se bloquea: el id del recurso sale del
    # SCOPE, no del resultado fallido.
    cache = [r for r in scope.recursos() if r[0].startswith("cache:")][0][0]
    ruta = ruta_de_recurso(tmp_path / "estado", cache)
    assert leer_fence(ruta) is not None and leer_fence(ruta).run_id == "run-1"


def test_adquisicion_parcial_compensa_solo_lo_propio(tmp_path: pathlib.Path) -> None:
    """C1: comparte un recurso (cache) con otra corrida pero no el juego; se compensa lo propio."""
    comun = _scope(tmp_path, juego="game-a", cache="overwrite/Grass")
    assert _adquirir(tmp_path, comun, run_id="run-1").ok

    otra = _scope(tmp_path, juego="game-b", cache="overwrite/Grass")
    resultado = _adquirir(tmp_path, otra, run_id="run-2")

    assert resultado.ok is False
    # El recurso exclusivo de la corrida nueva (game-b) se compensó; el ajeno (cache) sigue intacto.
    game_b = [r for r in otra.recursos() if r[0].startswith("game:")][0][0]
    assert not ruta_de_recurso(tmp_path / "estado", game_b).exists()
    cache = [r for r in otra.recursos() if r[0].startswith("cache:")][0][0]
    persistido = leer_fence(ruta_de_recurso(tmp_path / "estado", cache))
    assert persistido is not None and persistido.run_id == "run-1"


def test_consulta_es_solo_lectura(tmp_path: pathlib.Path) -> None:
    """I7: la consulta bloquea y NO borra el marcador, aunque el PID esté muerto."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok
    ruta = ruta_de_recurso(tmp_path / "estado", [r for r in scope.recursos() if r[0].startswith("cache:")][0][0])

    bloqueo = bloqueo_por_fence_scope(tmp_path / "estado", scope)

    assert bloqueo is not None
    assert ruta.exists(), "la consulta no libera"


def test_marcador_corrupto_bloquea(tmp_path: pathlib.Path) -> None:
    """I6: marcador ilegible ⇒ bloqueo, nunca «no existe»."""
    scope = _scope(tmp_path)
    cache = [r for r in scope.recursos() if r[0].startswith("cache:")][0][0]
    ruta = ruta_de_recurso(tmp_path / "estado", cache)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(b"{no es json")

    assert bloqueo_por_fence_scope(tmp_path / "estado", scope) is not None


def test_marcador_valido_en_json_pero_incompleto_bloquea(tmp_path: pathlib.Path) -> None:
    """T06: un marcador con escritura incompleta no equivale a ausencia."""
    scope = _scope(tmp_path)
    ruta = ruta_de_recurso(tmp_path / "estado", scope.recursos()[0][0])
    ruta.parent.mkdir(parents=True, exist_ok=True)
    incompleto = b'{"run_id":"en-curso","intento":0}'
    ruta.write_bytes(incompleto)
    assert bloqueo_por_fence_scope(tmp_path / "estado", scope) is not None
    assert ruta.read_bytes() == incompleto


@pytest.mark.skipif(os.name != "nt", reason="control de apertura exclusiva en Windows")
def test_marcador_sin_permiso_de_lectura_bloquea(tmp_path: pathlib.Path) -> None:
    """T06: Windows rechaza la lectura real mientras otro handle protege el marcador."""
    import ctypes
    from ctypes import wintypes

    scope = _scope(tmp_path)
    estado = tmp_path / "estado"
    assert _adquirir(tmp_path, scope, run_id="run-persistente").ok
    ruta = ruta_de_recurso(estado, scope.recursos()[0][0])
    antes = ruta.read_bytes()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    abrir = kernel32.CreateFileW
    abrir.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    abrir.restype = wintypes.HANDLE
    handle = abrir(str(ruta), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, wintypes.HANDLE(-1).value), ctypes.get_last_error()
    cerrar = kernel32.CloseHandle
    cerrar.argtypes = [wintypes.HANDLE]
    cerrar.restype = wintypes.BOOL
    try:
        with pytest.raises(PermissionError):
            ruta.read_bytes()
        assert bloqueo_por_fence_scope(estado, scope) is not None
    finally:
        assert cerrar(handle)
    assert ruta.read_bytes() == antes


def test_enlace_colgante_no_es_ausencia(tmp_path: pathlib.Path) -> None:
    """I6: un enlace (aunque su destino no exista) no equivale a «sin marcador»."""
    scope = _scope(tmp_path)
    cache = [r for r in scope.recursos() if r[0].startswith("cache:")][0][0]
    ruta = ruta_de_recurso(tmp_path / "estado", cache)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    destino = tmp_path / "inexistente.json"
    try:
        os.symlink(destino, ruta)
    except (OSError, NotImplementedError):
        pytest.skip("el sistema no permite crear enlaces sin privilegios")

    assert bloqueo_por_fence_scope(tmp_path / "estado", scope) is not None


def test_liberacion_requiere_autorizacion_explicita(tmp_path: pathlib.Path) -> None:
    """I5: sin autorización del dueño de los leases no se borra nada."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok

    liberacion = liberar_fence_scope(tmp_path / "estado", scope, run_id="run-1", autorizado=False)

    assert liberacion.ok is False
    assert liberacion.conservados


def test_liberacion_no_borra_marcador_ajeno(tmp_path: pathlib.Path) -> None:
    """I6: con run_id distinto no se elimina el marcador."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok

    liberacion = liberar_fence_scope(tmp_path / "estado", scope, run_id="run-2", autorizado=True)

    assert liberacion.ok is False
    assert any("pertenece a run-1" in c for c in liberacion.conservados)


def test_liberacion_propia_verifica_el_borrado(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I6: un unlink que falla no se reporta como liberado."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok

    def _falla(self: pathlib.Path, missing_ok: bool = False) -> None:
        raise OSError(13, "acceso denegado")

    monkeypatch.setattr(pathlib.Path, "unlink", _falla)

    liberacion = liberar_fence_scope(tmp_path / "estado", scope, run_id="run-1", autorizado=True)

    assert liberacion.ok is False
    assert liberacion.fallos


def test_liberacion_propia_sin_verificacion_de_ausencia_no_se_acredita(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I6: si la relectura posterior al unlink falla, el recurso no cuenta como liberado."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok

    def _falla(self: pathlib.Path, *args: object, **kwargs: object) -> bool:
        raise OSError(5, "error de E/S")

    monkeypatch.setattr(pathlib.Path, "exists", _falla)

    liberacion = liberar_fence_scope(tmp_path / "estado", scope, run_id="run-1", autorizado=True)

    assert liberacion.ok is False
    assert liberacion.liberados == ()
    assert len(liberacion.fallos) == len(scope.recursos())


def test_liberacion_propia_libera_todos_los_recursos(tmp_path: pathlib.Path) -> None:
    """Cierre demostrado: se liberan los tres marcadores propios y la consulta deja de bloquear."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok

    liberacion = liberar_fence_scope(tmp_path / "estado", scope, run_id="run-1", autorizado=True)

    assert liberacion.ok is True
    assert len(liberacion.liberados) == len(scope.recursos())
    assert bloqueo_por_fence_scope(tmp_path / "estado", scope) is None


@pytest.mark.parametrize(
    "error",
    [
        OSError(28, "sin espacio"),
        # Lo que levanta de verdad `_escribir_json_atomico` cuando falla `os.replace`.
        GrassCacheSafetyError("persistencia_fallida", "no se pudo reemplazar el marcador"),
    ],
    ids=["oserror", "error_tipado_del_helper"],
)
def test_actualizacion_conserva_marcador_anterior_si_falla(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """C1: un fallo de actualización conserva el marcador conservador anterior y no aborta el run."""
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok

    def _falla(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr("sky_claw.local.tools.grass_cache_fence._escribir_json_atomico", _falla)

    resultado = _adquirir(tmp_path, scope, run_id="run-1", intento=1)

    assert resultado.ok is False
    cache = [r for r in scope.recursos() if r[0].startswith("cache:")][0][0]
    persistido = leer_fence(ruta_de_recurso(tmp_path / "estado", cache))
    assert persistido is not None and persistido.run_id == "run-1" and persistido.intento == 0


def test_pid_vivo_se_reporta_pero_no_libera(tmp_path: pathlib.Path) -> None:
    """I7: el estado del PID es diagnóstico; no habilita liberación."""
    scope = _scope(tmp_path)
    ruta = ruta_de_recurso(tmp_path / "estado", [r for r in scope.recursos() if r[0].startswith("cache:")][0][0])
    ruta.parent.mkdir(parents=True, exist_ok=True)
    marcador = json.dumps(
        {
            "run_id": "run-1",
            "intento": 0,
            "lanzamiento": "atribuido",
            "pid": os.getpid(),
            "create_time": psutil.Process().create_time(),
            "modo": "new",
            "game_path": "g",
            "overwrite_grass_dir": "c",
            "creado": "2026-11-26T00:00:00",
            "recurso": "cache:x",
        }
    )
    ruta.write_bytes(marcador.encode("utf-8"))

    assert bloqueo_por_fence_scope(tmp_path / "estado", scope) is not None
    assert ruta.exists()


# ---------------------------------------------------------------------------
# Brechas de validación C3/C4 exigidas por el propietario de Fase F
# ---------------------------------------------------------------------------


def test_mismo_skyrim_con_distintos_caches_bloquea_por_el_recurso_juego(tmp_path: pathlib.Path) -> None:
    """C3/C4: mismo Skyrim con cachés distintos ⇒ la exclusión por ``game`` es efectiva.

    Las raíces MO2 también difieren, así que el ÚNICO recurso físico compartido es el juego. Si el
    fence no cubriera ``game``, la segunda adquisición pasaría y dos rituales usarían el mismo
    Skyrim a la vez.
    """
    primero = FenceScope.desde_config(
        game_path=tmp_path / "game",
        overwrite_grass_dir=tmp_path / "mo2-a" / "overwrite" / "Grass",
    )
    segundo_scope = FenceScope.desde_config(
        game_path=tmp_path / "game",
        overwrite_grass_dir=tmp_path / "mo2-b" / "overwrite" / "Grass",
    )
    comunes = {rid for rid, _ in primero.recursos()} & {rid for rid, _ in segundo_scope.recursos()}
    assert comunes and all(rid.startswith("game:") for rid in comunes), "sólo el juego es compartido"

    assert _adquirir(tmp_path, primero, run_id="run-1").ok

    segunda = _adquirir(tmp_path, segundo_scope, run_id="run-2")

    assert segunda.ok is False, "el juego compartido impide el segundo ritual"
    marcador = leer_fence(ruta_de_recurso(tmp_path / "estado", next(iter(comunes))))
    assert marcador is not None and marcador.run_id == "run-1", "el marcador ajeno no se sobrescribe"


def test_recursos_fisicos_independientes_no_producen_bloqueo_falso(tmp_path: pathlib.Path) -> None:
    """C4: dos scopes sin NINGÚN recurso físico en común no producen un falso bloqueo."""
    primero = FenceScope.desde_config(
        game_path=tmp_path / "game-a",
        overwrite_grass_dir=tmp_path / "mo2-a" / "overwrite" / "Grass",
    )
    segundo_scope = FenceScope.desde_config(
        game_path=tmp_path / "game-b",
        overwrite_grass_dir=tmp_path / "mo2-b" / "overwrite" / "Grass",
    )
    ids_a = {rid for rid, _ in primero.recursos()}
    ids_b = {rid for rid, _ in segundo_scope.recursos()}
    assert not ids_a & ids_b, "el caso exige recursos completamente independientes"

    assert _adquirir(tmp_path, primero, run_id="run-1").ok
    assert _adquirir(tmp_path, segundo_scope, run_id="run-2").ok, "no hay bloqueo falso"

    estado = tmp_path / "estado"
    assert bloqueo_por_fence_scope(estado, primero) is not None
    assert bloqueo_por_fence_scope(estado, segundo_scope) is not None
    for rid in ids_a:
        marcador = leer_fence(ruta_de_recurso(estado, rid))
        assert marcador is not None and marcador.run_id == "run-1"
    for rid in ids_b:
        marcador = leer_fence(ruta_de_recurso(estado, rid))
        assert marcador is not None and marcador.run_id == "run-2"


def test_recursos_mo2_compartidos_bloquean_aunque_juego_y_cache_difieran(tmp_path: pathlib.Path) -> None:
    """C3/C4: el perfil temporal y el mod de config comparten raíz MO2 y NO están en el DTO.

    Juego y caché son distintos: el ÚNICO recurso común es ``mo2``. Omitirlo por no venir en la
    configuración autorizaría dos rituales sobre el mismo clon y el mismo mod de configuración.
    """
    primero = FenceScope.desde_config(
        game_path=tmp_path / "game-a",
        overwrite_grass_dir=tmp_path / "mo2" / "overwrite" / "Grass-A",
    )
    segundo_scope = FenceScope.desde_config(
        game_path=tmp_path / "game-b",
        overwrite_grass_dir=tmp_path / "mo2" / "overwrite" / "Grass-B",
    )
    comunes = {rid for rid, _ in primero.recursos()} & {rid for rid, _ in segundo_scope.recursos()}
    assert comunes and all(rid.startswith("mo2:") for rid in comunes), "sólo MO2 es compartido"

    assert _adquirir(tmp_path, primero, run_id="run-1").ok

    segunda = _adquirir(tmp_path, segundo_scope, run_id="run-2")

    assert segunda.ok is False, "la raíz MO2 compartida impide el segundo ritual"
    marcador = leer_fence(ruta_de_recurso(tmp_path / "estado", next(iter(comunes))))
    assert marcador is not None and marcador.run_id == "run-1"


def test_marcador_sustituido_antes_de_liberar_no_se_elimina(tmp_path: pathlib.Path) -> None:
    """C2/I6: se RELEE el marcador persistido; si otra corrida lo sustituyó, se conserva.

    El dueño legítimo pide liberar con ``run_id='run-1'``, pero en disco ya hay un marcador de
    ``run-2``. Liberar por la identidad en memoria borraría el fence ajeno (C2 exige releer).
    """
    scope = _scope(tmp_path)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok
    cache = [r for r in scope.recursos() if r[0].startswith("cache:")][0][0]
    ruta = ruta_de_recurso(tmp_path / "estado", cache)
    ajeno = FenceProceso(
        run_id="run-2",
        intento=0,
        lanzamiento="atribuido",
        pid=None,
        create_time=None,
        modo="new",
        game_path="g",
        overwrite_grass_dir="c",
        creado="2026-11-27T00:00:00",
        recurso=cache,
    )
    ruta.write_bytes(json.dumps(ajeno.a_dict(), ensure_ascii=False).encode("utf-8"))

    liberacion = liberar_fence_scope(tmp_path / "estado", scope, run_id="run-1", autorizado=True)

    assert liberacion.ok is False
    assert any("pertenece a run-2" in c for c in liberacion.conservados)
    persistido = leer_fence(ruta)
    assert persistido is not None and persistido.run_id == "run-2", "no se elimina el marcador ajeno"


def test_primitiva_enlace_colgante_es_bloqueo_sin_crear_symlink(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """I6/C1: complemento DETERMINISTA del test de enlace colgante (SKIPPED en este host).

    ``test_enlace_colgante_no_es_ausencia`` no puede crear symlinks sin privilegios y queda
    SKIPPED; NO se contabiliza como PASS. Acá se fuerza la MISMA primitiva (``Path.is_symlink`` →
    ``FenceCorruptoError`` → bloqueo conservador) sin elevar privilegios ni tocar la seguridad
    del host.
    """
    scope = _scope(tmp_path)
    cache = [r for r in scope.recursos() if r[0].startswith("cache:")][0][0]
    ruta = ruta_de_recurso(tmp_path / "estado", cache)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(b"{}")
    real_is_symlink = pathlib.Path.is_symlink

    def _es_enlace(candidato: pathlib.Path) -> bool:
        return True if candidato == ruta else real_is_symlink(candidato)

    monkeypatch.setattr(pathlib.Path, "is_symlink", _es_enlace)

    with pytest.raises(FenceCorruptoError, match="es un enlace"):
        leer_fence(ruta)
    assert bloqueo_por_fence_scope(tmp_path / "estado", scope) is not None


def test_compensacion_fallida_conserva_el_marcador_y_lo_identifica(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Si el unlink de la compensación falla, el marcador se conserva y el log nombra la adquisición fallida."""
    import logging

    from sky_claw.local.tools import grass_cache_fence

    scope = _scope(tmp_path)
    creados: list[tuple[pathlib.Path, str]] = []
    assert _adquirir(tmp_path, scope, run_id="run-fallida").ok
    for recurso, _ in scope.recursos():
        creados.append((ruta_de_recurso(tmp_path / "estado", recurso), recurso))

    def _falla(self: pathlib.Path, missing_ok: bool = False) -> None:
        raise OSError(32, "en uso por otro proceso")

    monkeypatch.setattr(pathlib.Path, "unlink", _falla)
    with caplog.at_level(logging.WARNING, logger=grass_cache_fence.__name__):
        grass_cache_fence._compensar(creados, "run-fallida")

    assert all(ruta.exists() for ruta, _ in creados)
    avisos = [r.getMessage() for r in caplog.records if "Compensación: no se pudo retirar" in r.getMessage()]
    assert len(avisos) == len(creados)
    assert all("run_id=run-fallida" in aviso for aviso in avisos)


# ---------------------------------------------------------------------------
# El aviso dice qué archivos retirar
# ---------------------------------------------------------------------------


def _scope_de_mo2(tmp_path: pathlib.Path, *, juego: str = "game") -> FenceScope:
    """El mayor alcance que arma el servicio: MO2 con la instalación y los datos en carpetas distintas."""
    datos = tmp_path / "entorno" / "datos"
    return FenceScope.desde_config(
        game_path=tmp_path / "entorno" / juego,
        overwrite_grass_dir=datos / "overwrite" / "Grass",
        rutas_mo2=(tmp_path / "entorno" / "instalacion", datos, datos / "profiles", datos / "mods"),
    )


def _marcadores(tmp_path: pathlib.Path) -> set[str]:
    return {ruta.name for ruta in (tmp_path / "estado" / "fence").iterdir()}


def _nombrados(aviso: str | None) -> set[str]:
    return set(re.findall(r"fence_\w+\.json", aviso or ""))


@pytest.mark.parametrize("ilegibles", ["ninguno", "uno", "todos"])
@pytest.mark.parametrize("via", ["consulta", "adquisicion"])
def test_el_aviso_nombra_todos_los_marcadores_que_hay_que_retirar(
    tmp_path: pathlib.Path, via: str, ilegibles: str
) -> None:
    """Una corrida cortada deja un marcador por recurso: retirar sólo el primero volvía a bloquear con el siguiente."""
    scope = _scope_de_mo2(tmp_path)
    estado = tmp_path / "estado"
    assert _adquirir(tmp_path, scope, run_id="run-1").ok
    presentes = _marcadores(tmp_path)
    assert len(presentes) == len(scope.recursos()) == 6
    for nombre in sorted(presentes)[: {"ninguno": 0, "uno": 1, "todos": 6}[ilegibles]]:
        (estado / "fence" / nombre).write_bytes(b"{no es json")

    aviso = (
        bloqueo_por_fence_scope(estado, scope)
        if via == "consulta"
        else _adquirir(tmp_path, scope, run_id="run-2").bloqueo
    )

    assert aviso is not None
    assert _nombrados(aviso) == presentes
    assert str(estado / "fence") in aviso
    assert "SkyrimSE.exe" in aviso, "retirarlos exige comprobar antes que no quede nada de esa corrida"
    apartados = tmp_path / "apartados"
    apartados.mkdir()
    for nombre in _nombrados(aviso):
        (estado / "fence" / nombre).rename(apartados / nombre)
    assert _adquirir(tmp_path, scope, run_id="run-2").ok, "seguir el aviso al pie de la letra destraba la generación"


def test_el_aviso_no_pide_retirar_marcadores_propios_ni_de_recursos_ajenos(tmp_path: pathlib.Path) -> None:
    primero, segundo = _scope_de_mo2(tmp_path), _scope_de_mo2(tmp_path, juego="otro-juego")
    propio = FenceScope(game_path=segundo.game_path, overwrite_grass_dir=None)
    assert _adquirir(tmp_path, primero, run_id="run-1").ok
    assert _adquirir(tmp_path, propio, run_id="run-2").ok

    aviso = _adquirir(tmp_path, segundo, run_id="run-2").bloqueo

    compartidos = {rid for rid, _ in primero.recursos()} & {rid for rid, _ in segundo.recursos()}
    assert _nombrados(aviso) == {ruta_de_recurso(tmp_path, rid).name for rid in compartidos}
    assert "run-2" not in (aviso or "")


def test_el_aviso_reune_los_marcadores_de_corridas_distintas(tmp_path: pathlib.Path) -> None:
    scope = _scope_de_mo2(tmp_path)
    solo_juego = FenceScope(game_path=scope.game_path, overwrite_grass_dir=None)
    otro_juego = _scope_de_mo2(tmp_path, juego="otro-juego")
    assert _adquirir(tmp_path, solo_juego, run_id="run-1").ok
    assert _adquirir(tmp_path, otro_juego, run_id="run-2").ok

    aviso = bloqueo_por_fence_scope(tmp_path / "estado", scope)

    assert _nombrados(aviso) == {ruta_de_recurso(tmp_path, rid).name for rid, _ in scope.recursos()}
    assert "y 1 más" in (aviso or "")


def test_si_la_otra_corrida_suelta_el_marcador_no_se_reserva_ni_se_pide_retirar_nada(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sky_claw.local.tools import grass_cache_fence as fence

    scope = FenceScope(game_path=tmp_path / "game", overwrite_grass_dir=None)
    assert _adquirir(tmp_path, scope, run_id="run-1").ok
    ruta = ruta_de_recurso(tmp_path / "estado", scope.recursos()[0][0])
    monkeypatch.setattr(fence, "_compensar", lambda *_a: ruta.unlink())

    resultado = _adquirir(tmp_path, scope, run_id="run-2")

    assert not resultado.ok
    assert resultado.bloqueo and "Volvé a intentarlo" in resultado.bloqueo
    assert not _nombrados(resultado.bloqueo)


@pytest.mark.parametrize("largo", [57, 105, 150, 240])
def test_el_aviso_entra_completo_en_el_mensaje_que_ven_la_forja_y_el_agente(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, largo: int
) -> None:
    """El gestor corta el mensaje: un nombre de archivo cortado no se puede buscar. ``largo`` es el de la carpeta de
    estado: 57 con un usuario de Windows de 20 letras, 240 cerca del máximo que admite una ruta."""
    from sky_claw.app.agent.tools.grass_tools import GENERAR, _resultado
    from sky_claw.local.tools import grass_cache_fence as fence

    scope = _scope_de_mo2(tmp_path)
    assert adquirir_fence(
        tmp_path / "estado",
        scope,
        run_id="0123456789abcdef" * 2,
        intento=12,
        lanzamiento="solicitado_sin_atribucion",
        pid=2147483646,
        create_time=1.0,
        modo="new",
        creado="2026-12-31T00:00:00",
    ).ok
    en_disco = {ruta.name: fence.leer_fence(ruta) for ruta in (tmp_path / "estado" / "fence").iterdir()}
    monkeypatch.setattr(fence, "leer_fence", lambda ruta: en_disco[ruta.name])
    raiz = pathlib.Path("C:/" + "e" * (largo - 3))

    aviso = bloqueo_por_fence_scope(raiz, scope)

    assert aviso is not None
    visible = _resultado(GENERAR, {"success": False, "message": aviso}, modo="new")["message"]
    assert visible == aviso
    assert _nombrados(visible) == set(en_disco) and len(en_disco) == 6
    assert str(raiz / "fence") in visible
    assert "previo SIN cierre" in visible and "SkyrimSE.exe" in visible and "NO alcanza" in visible
