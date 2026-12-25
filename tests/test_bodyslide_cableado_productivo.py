"""PR A de la Activación: el runner de BodySlide que arma la app.

Dos propiedades, las dos del mecanismo:

- ``quiet_verified`` no se declara: sale de un registro cerrado de binarios atestiguados en rig
  (D7). Un binario desconocido no se lanza.
- el runner productivo nunca lanza fuera de MO2: recibe el lanzador brokered o una guardia que
  falla cerrada, nunca el standalone por defecto.
"""

from __future__ import annotations

import ast
import hashlib
import os
import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from sky_claw.local.mo2 import brokered_bodyslide
from sky_claw.local.mo2.brokered_bodyslide import BrokeredBodySlideLanzador, VfsRequiredBodySlideLanzador
from sky_claw.local.tools import bodyslide_binarios, bodyslide_service
from sky_claw.local.tools.bodyslide_cableado import MOD_SCRATCH_DE_BODYSLIDE
from sky_claw.local.tools.bodyslide_salida import NOMBRE_DEL_MOD_DE_SALIDA

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_HASH_6_2_0 = "356a6b79de9efe5ecbf5cad136193dd1f29ef21e5b7976f7981c889139445a3a"


def test_el_registro_de_binarios_es_cerrado() -> None:
    """Cada entrada nueva exige evidencia de rig: agregarla rompe este test a propósito."""
    assert {(b.version, b.sha256) for b in bodyslide_binarios.BODYSLIDE_BINARIOS_ATESTIGUADOS} == {
        ("6.2.0", _HASH_6_2_0)
    }


def test_un_binario_desconocido_o_ausente_no_esta_atestiguado(tmp_path: pathlib.Path) -> None:
    exe = tmp_path / "BodySlide.exe"
    exe.write_bytes(b"otro binario")
    assert bodyslide_binarios.es_binario_atestiguado(exe) is False
    assert bodyslide_binarios.es_binario_atestiguado(tmp_path / "no-existe.exe") is False


def _atestiguar(exe: pathlib.Path) -> object:
    entrada = bodyslide_binarios.BinarioAtestiguado("prueba", hashlib.sha256(exe.read_bytes()).hexdigest())
    return patch.object(bodyslide_binarios, "BODYSLIDE_BINARIOS_ATESTIGUADOS", frozenset({entrada}))


def _registry(tmp_path: pathlib.Path, *, broker: object | None) -> tuple[object, pathlib.Path]:
    from sky_claw.app.agent.tools import AsyncToolRegistry

    mods = tmp_path / "mo2" / "mods"
    exe = mods / "BodySlide and Outfit Studio" / "CalienteTools" / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"bodyslide de prueba")
    (tmp_path / "game" / "Data").mkdir(parents=True)
    mo2 = SimpleNamespace(
        install_root=tmp_path / "mo2", data_root=tmp_path / "mo2", mods_dir=mods, root=tmp_path / "mo2"
    )
    registry = AsyncToolRegistry(
        registry=MagicMock(),
        mo2=mo2,
        sync_engine=MagicMock(),
        local_cfg=SimpleNamespace(bodyslide_exe=str(exe), skyrim_path=str(tmp_path / "game")),
        vfs_broker=broker,
        vfs_instance_id="instancia" if broker is not None else None,
        mo2_profile="PR2",
    )
    return registry, exe


def _poner_scratch(
    tmp_path: pathlib.Path,
    modlist: str | None = f"+{MOD_SCRATCH_DE_BODYSLIDE}\n",
    *,
    carpeta: str = MOD_SCRATCH_DE_BODYSLIDE,
) -> pathlib.Path:
    """El mod Scratch con su carpeta propia y el ``modlist.txt`` del perfil. ``None``: sin modlist."""
    scratch = tmp_path / "mo2" / "mods" / carpeta
    scratch.mkdir()
    perfil = tmp_path / "mo2" / "profiles" / "PR2"
    perfil.mkdir(parents=True)
    if modlist is not None:
        (perfil / "modlist.txt").write_text(modlist, encoding="utf-8")
    return scratch


def _runner(registry: object) -> object:
    return registry.bodyslide_cableado.runner()  # type: ignore[attr-defined]


def test_quiet_sale_del_registro_y_no_de_la_config(tmp_path: pathlib.Path) -> None:
    registry, exe = _registry(tmp_path, broker=MagicMock())
    assert _runner(registry).config.quiet_verified is False  # type: ignore[attr-defined]
    with _atestiguar(exe):
        assert _runner(registry).config.quiet_verified is True  # type: ignore[attr-defined]


def test_con_la_barrera_baja_el_runner_no_puede_lanzar(tmp_path: pathlib.Path) -> None:
    registry, _ = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path)
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", False):
        lanzador = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(lanzador, VfsRequiredBodySlideLanzador)


def test_con_la_barrera_alta_el_runner_lanza_bajo_mo2(tmp_path: pathlib.Path) -> None:
    registry, _ = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path)
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        lanzador = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(lanzador, BrokeredBodySlideLanzador)
    assert lanzador._profile == "PR2"
    assert lanzador._overwrite_mod == MOD_SCRATCH_DE_BODYSLIDE
    assert lanzador._virtual_data_dir == tmp_path / "game" / "Data"


@pytest.mark.parametrize("con_broker,con_scratch", [(False, True), (True, False)], ids=["sin-broker", "sin-scratch"])
def test_sin_lo_necesario_falla_cerrado_y_nunca_va_a_standalone(
    tmp_path: pathlib.Path, con_broker: bool, con_scratch: bool
) -> None:
    registry, _ = _registry(tmp_path, broker=MagicMock() if con_broker else None)
    if con_scratch:
        _poner_scratch(tmp_path)
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        lanzador = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(lanzador, VfsRequiredBodySlideLanzador)


def test_app_context_le_pasa_el_broker_al_registry() -> None:
    arbol = ast.parse((_RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    llamadas = [
        n for n in ast.walk(arbol) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "AsyncToolRegistry"
    ]
    assert llamadas
    for llamada in llamadas:
        assert {"vfs_broker", "vfs_instance_id"} <= {k.arg for k in llamada.keywords}


async def test_el_lanzador_rechaza_un_binario_sin_atestiguar_antes_de_pedir_el_job(tmp_path: pathlib.Path) -> None:
    """Cierra la ventana entre resolver el runner y lanzar: lo que viaja al worker está atestiguado."""
    from sky_claw.local.tools.bodyslide_lanzador import PedidoDeLanzamiento

    registry, exe = _registry(tmp_path, broker=MagicMock())
    broker = MagicMock()
    lanzador = BrokeredBodySlideLanzador(
        broker=broker,
        instance_id="instancia",
        profile="PR2",
        data_root=tmp_path / "mo2",
        mods_dir=tmp_path / "mo2" / "mods",
        install_root=tmp_path / "mo2",
        virtual_data_dir=tmp_path / "game" / "Data",
    )
    pedido = PedidoDeLanzamiento(
        exe=exe,
        cwd=exe.parent,
        argv=(),
        timeout=60,
        group="CBBE",
        target=str(tmp_path / "salida"),
        preset=None,
        preset_verified=False,
        build_morphs=False,
        quiet_verified=True,
        run_id="corrida",
    )
    with pytest.raises(RuntimeError, match="no está atestiguado"):
        await lanzador.lanzar(pedido)
    broker.submit.assert_not_called()


# --- Revisión adversarial del PR A: el entorno se revalida al lanzar y el exe tiene que ser propio ---


def _lanzador_de(tmp_path: pathlib.Path, *, broker: object) -> BrokeredBodySlideLanzador:
    return BrokeredBodySlideLanzador(
        broker=broker,  # type: ignore[arg-type]
        instance_id="instancia",
        profile="PR2",
        data_root=tmp_path / "mo2",
        mods_dir=tmp_path / "mo2" / "mods",
        install_root=tmp_path / "mo2",
        virtual_data_dir=tmp_path / "game" / "Data",
        overwrite_mod=MOD_SCRATCH_DE_BODYSLIDE,
    )


def _pedido_de(tmp_path: pathlib.Path, exe: pathlib.Path) -> object:
    from sky_claw.local.tools.bodyslide_lanzador import PedidoDeLanzamiento

    return PedidoDeLanzamiento(
        exe=exe,
        cwd=exe.parent,
        argv=(),
        timeout=60,
        group="CBBE",
        target=str(tmp_path / "salida"),
        preset=None,
        preset_verified=False,
        build_morphs=False,
        quiet_verified=True,
        run_id="corrida",
    )


async def test_si_el_scratch_desaparece_antes_de_lanzar_no_se_pide_el_job(tmp_path: pathlib.Path) -> None:
    """El resolver lo vio, pero la aprobación del operador pudo tardar: ``lanzar`` lo vuelve a mirar."""
    registry, exe = _registry(tmp_path, broker=MagicMock())
    scratch = _poner_scratch(tmp_path)
    broker = MagicMock()
    lanzador = _lanzador_de(tmp_path, broker=broker)
    scratch.rmdir()
    with _atestiguar(exe), pytest.raises(RuntimeError, match="falta el mod"):
        await lanzador.lanzar(_pedido_de(tmp_path, exe))  # type: ignore[arg-type]
    broker.submit.assert_not_called()


async def test_un_scratch_que_es_un_enlace_se_rechaza_al_lanzar(tmp_path: pathlib.Path) -> None:
    registry, exe = _registry(tmp_path, broker=MagicMock())
    ajena = tmp_path / "ajena"
    ajena.mkdir()
    try:
        (tmp_path / "mo2" / "mods" / MOD_SCRATCH_DE_BODYSLIDE).symlink_to(ajena, target_is_directory=True)
    except OSError:
        pytest.skip("este equipo no permite crear enlaces simbólicos")
    broker = MagicMock()
    with _atestiguar(exe), pytest.raises(RuntimeError, match="enlace"):
        await _lanzador_de(tmp_path, broker=broker).lanzar(_pedido_de(tmp_path, exe))  # type: ignore[arg-type]
    broker.submit.assert_not_called()


def test_si_la_ruta_de_skyrim_no_existe_el_runner_no_usa_la_instalacion_de_mo2(tmp_path: pathlib.Path) -> None:
    """``_runner_game_path`` cae a la raíz de MO2: de ahí no puede salir el ``Data`` virtual."""
    registry, _ = _registry(tmp_path, broker=MagicMock())
    registry._local_cfg.skyrim_path = str(tmp_path / "no-existe")  # type: ignore[attr-defined]
    _poner_scratch(tmp_path)
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        lanzador = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(lanzador, VfsRequiredBodySlideLanzador)


def test_un_exe_con_dos_enlaces_fisicos_no_esta_atestiguado(tmp_path: pathlib.Path) -> None:
    exe = tmp_path / "BodySlide.exe"
    exe.write_bytes(b"binario")
    with _atestiguar(exe):
        assert bodyslide_binarios.es_binario_atestiguado(exe) is True
        os_link = tmp_path / "otro-nombre.exe"
        try:
            os_link.hardlink_to(exe)
        except OSError:
            pytest.skip("este equipo no permite crear enlaces duros")
        assert bodyslide_binarios.es_binario_atestiguado(exe) is False
        assert "enlaces duros" in str(bodyslide_binarios.motivo_del_exe_no_apto(exe))


async def test_el_lanzador_rechaza_un_exe_con_dos_enlaces_fisicos(tmp_path: pathlib.Path) -> None:
    registry, exe = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path)
    try:
        (tmp_path / "otro-nombre.exe").hardlink_to(exe)
    except OSError:
        pytest.skip("este equipo no permite crear enlaces duros")
    broker = MagicMock()
    with _atestiguar(exe), pytest.raises(RuntimeError, match="enlaces duros"):
        await _lanzador_de(tmp_path, broker=broker).lanzar(_pedido_de(tmp_path, exe))  # type: ignore[arg-type]
    broker.submit.assert_not_called()


# --- AC-1 del rig (2026-12-25): MO2 no acepta un mod deshabilitado como carpeta de escritura ---

_SCRATCH_NO_LISTO = {
    "deshabilitado": f"-{MOD_SCRATCH_DE_BODYSLIDE}\n",
    "ausente": "+CBBE\n",
    "duplicado": f"+{MOD_SCRATCH_DE_BODYSLIDE}\n" * 2,
    "modlist_inexistente": None,
}


@pytest.mark.parametrize("modlist", _SCRATCH_NO_LISTO.values(), ids=_SCRATCH_NO_LISTO.keys())
def test_con_el_scratch_sin_habilitar_el_runner_recibe_la_guardia(tmp_path: pathlib.Path, modlist: str | None) -> None:
    registry, _ = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path, modlist)
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        lanzador = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(lanzador, VfsRequiredBodySlideLanzador)


@pytest.mark.parametrize("modlist", _SCRATCH_NO_LISTO.values(), ids=_SCRATCH_NO_LISTO.keys())
async def test_con_el_scratch_sin_habilitar_no_se_pide_el_job(tmp_path: pathlib.Path, modlist: str | None) -> None:
    """MO2 abría una ventana de error, no lanzaba nada y la instancia terminaba en cuarentena."""
    registry, exe = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path, modlist)
    broker = MagicMock()
    with (
        _atestiguar(exe),
        pytest.raises(RuntimeError, match=f"'{MOD_SCRATCH_DE_BODYSLIDE}'.* habilitado.*BodySlide no se lanza"),
    ):
        await _lanzador_de(tmp_path, broker=broker).lanzar(_pedido_de(tmp_path, exe))  # type: ignore[arg-type]
    broker.submit.assert_not_called()


def test_el_modlist_con_otras_mayusculas_nombra_al_mismo_mod(tmp_path: pathlib.Path) -> None:
    """MO2 busca los mods del ``modlist.txt`` sin distinguir mayúsculas: está habilitado y no se rechaza."""
    registry, _ = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path, f"+{MOD_SCRATCH_DE_BODYSLIDE.lower()}\n")
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        lanzador = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(lanzador, BrokeredBodySlideLanzador)


async def test_la_carpeta_con_otras_mayusculas_se_rechaza_al_resolver_y_al_lanzar(tmp_path: pathlib.Path) -> None:
    """MO2 2.5.2 compara la carpeta de escritura letra por letra con el nombre en disco (``fileMapping``).

    Con la carpeta en minúsculas daría el mismo error que con el mod deshabilitado, aunque esté habilitado.
    En un disco que distingue mayúsculas (CI POSIX) es directamente otra carpeta: falta el mod.
    """
    otra = MOD_SCRATCH_DE_BODYSLIDE.lower()
    esperado = "otras mayúsculas" if os.name == "nt" else "falta el mod"
    registry, exe = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path, f"+{otra}\n", carpeta=otra)
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        guardia = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(guardia, VfsRequiredBodySlideLanzador)
    assert esperado in guardia.reason
    broker = MagicMock()
    with _atestiguar(exe), pytest.raises(RuntimeError, match=esperado):
        await _lanzador_de(tmp_path, broker=broker).lanzar(_pedido_de(tmp_path, exe))  # type: ignore[arg-type]
    broker.submit.assert_not_called()


def test_si_no_se_puede_listar_la_carpeta_de_mods_hay_un_motivo_y_no_una_excepcion(tmp_path: pathlib.Path) -> None:
    registry, _ = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path)
    with (
        patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True),
        patch.object(brokered_bodyslide.os, "listdir", side_effect=PermissionError("acceso denegado")),
    ):
        lanzador = _runner(registry).config.lanzador  # type: ignore[attr-defined]
    assert isinstance(lanzador, VfsRequiredBodySlideLanzador)
    assert "acceso denegado" in lanzador.reason


def test_el_aviso_nombra_el_mod_y_dice_que_hacer(tmp_path: pathlib.Path) -> None:
    registry, _ = _registry(tmp_path, broker=MagicMock())
    _poner_scratch(tmp_path, _SCRATCH_NO_LISTO["deshabilitado"])
    with patch.object(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True):
        motivo = _runner(registry).config.lanzador.reason  # type: ignore[attr-defined]
    assert f"'{MOD_SCRATCH_DE_BODYSLIDE}' no está habilitado" in motivo
    assert "habilitalo" in motivo


def test_la_guia_pide_habilitados_todos_los_mods_que_exige_el_codigo() -> None:
    """La guía decía que habilitar Scratch «no hace falta»: seguirla llevaba al fallo de AC-1."""
    guia = (_RAIZ / "docs" / "user" / "bodyslide.md").read_text(encoding="utf-8")
    filas = [[c.strip() for c in linea.strip().strip("|").split("|")] for linea in guia.splitlines() if "|" in linea]
    pedidos = {f[0].strip("`"): f[2] for f in filas if len(f) == 3 and f[0].startswith("`Sky-Claw BodySlide")}
    assert pedidos == {NOMBRE_DEL_MOD_DE_SALIDA: "Sí", MOD_SCRATCH_DE_BODYSLIDE: "Sí"}


def test_solo_bodyslide_fuerza_una_carpeta_de_escritura_en_produccion() -> None:
    """Quien fuerce otro mod como overwrite tiene que exigirlo habilitado: MO2 rechaza uno deshabilitado.

    Enumera las llamadas que ELIGEN el mod; las que reenvían el parámetro recibido no cuentan.
    """
    reenvios = {"overwrite_mod", "self._overwrite_mod", "None"}
    eligen: set[tuple[str, str, str]] = set()
    for archivo in sorted((_RAIZ / "sky_claw").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if not isinstance(nodo, ast.Call):
                continue
            for k in nodo.keywords:
                if k.arg == "overwrite_mod" and ast.unparse(k.value) not in reenvios:
                    ruta = archivo.relative_to(_RAIZ).as_posix()
                    eligen.add((ruta, ast.unparse(nodo.func), ast.unparse(k.value)))
    registry = "sky_claw/app/agent/tools/__init__.py"
    assert eligen == {
        (registry, "resolve_bodyslide_lanzador", "MOD_SCRATCH_DE_BODYSLIDE"),
        # El puente reconstruye el pedido que recibió del broker: tampoco elige.
        ("sky_claw/local/mo2/plugin_bundle/skyclaw_bridge/runtime.py", "LaunchRequest", "overwrite"),
    }
