"""Contrato de frescura de etapa 6 antes de Synthesis."""

from pathlib import Path

import pytest

from sky_claw.local.tools.etapa6_testigos import AlmacenJSON, clave_de_testigo
from sky_claw.local.tools.stage_readiness import StageReadinessState, capturar_perfil, evaluar_etapa6
from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen


@pytest.fixture
def escenario(tmp_path: Path):
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    (perfil / "plugins.txt").write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    (perfil / "modlist.txt").write_text("", encoding="utf-8")
    overwrite = mo2 / "overwrite"
    overwrite.mkdir()
    parche = overwrite / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche nuevo")
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    almacen = AlmacenJSON(tmp_path / "estado" / "etapa6_testigos.json")
    destino = game / "Data" / parche.name
    clave = clave_de_testigo(plugins_txt=perfil / "plugins.txt", destino_data=destino)
    almacen.guardar(
        clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(perfil / "plugins.txt")
    )
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=perfil / "plugins.txt", destino_data=destino, testigo_previo=None, almacen=almacen
    )
    return perfil, game, mo2, parche, almacen


def _estado(escenario, *, perfil=None):
    original, game, mo2, _, almacen = escenario
    return evaluar_etapa6(
        perfil=perfil or original,
        game=game,
        mo2=mo2,
        mods_dir=mo2 / "mods",
        outputs_plugins=("Synthesis.esp", "Synthesis_2.esp"),
        almacen=almacen,
        # ``capturar_perfil`` importado por nombre: los tests que sustituyen el del módulo
        # siguen afectando sólo la relectura de estabilidad de ``evaluar_etapa6``.
        captura=capturar_perfil(perfil or original),
    )


def test_recibo_activo_y_splits_no_invalidan(escenario) -> None:
    perfil, _, _, _, _ = escenario
    assert _estado(escenario) is StageReadinessState.COMMITTED_FRESH
    with (perfil / "plugins.txt").open("a", encoding="utf-8") as archivo:
        archivo.write("*Synthesis.esp\n*Synthesis_2.esp\n")
    assert _estado(escenario) is StageReadinessState.COMMITTED_FRESH


def test_parche_alterado_invalida(escenario) -> None:
    escenario[3].write_bytes(b"alterado")
    assert _estado(escenario) is StageReadinessState.STALE


def test_entrada_cambiada_invalida(escenario) -> None:
    perfil = escenario[0]
    (perfil / "loadorder.txt").write_text("Skyrim.esm\n", encoding="utf-8")
    assert _estado(escenario) is StageReadinessState.STALE


def test_perfil_ajeno_no_hereda_recibo(escenario) -> None:
    perfil = escenario[0].parent / "Otro"
    perfil.mkdir()
    (perfil / "plugins.txt").write_bytes((escenario[0] / "plugins.txt").read_bytes())
    (perfil / "modlist.txt").write_bytes(b"")
    assert _estado(escenario, perfil=perfil) is StageReadinessState.MISSING


def test_patch_deshabilitado_bloquea(escenario) -> None:
    perfil = escenario[0]
    (perfil / "plugins.txt").write_text("*Skyrim.esm\nBashed Patch, 0.esp\n", encoding="utf-8")
    assert _estado(escenario) is StageReadinessState.STALE


def test_modlist_ausente_permite_ganador_inequivoco_en_overwrite(tmp_path: Path) -> None:
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    plugins = perfil / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    parche = mo2 / "overwrite" / "Bashed Patch, 0.esp"
    parche.parent.mkdir()
    parche.write_bytes(b"parche")
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    destino = game / "Data" / parche.name
    almacen = AlmacenJSON(tmp_path / "estado" / "etapa6_testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert (
        evaluar_etapa6(
            perfil=perfil,
            game=game,
            mo2=mo2,
            mods_dir=None,
            outputs_plugins=(),
            almacen=almacen,
            captura=capturar_perfil(perfil),
        )
        is StageReadinessState.COMMITTED_FRESH
    )


def test_censo_ast_de_puntos_de_entrada_y_guard_bajo_lock() -> None:
    """Una superficie nueva no puede lanzar etapa 7 sin pasar por el servicio único."""
    import ast

    raiz = Path(__file__).resolve().parents[1]
    callers = []
    constructores = []
    for archivo in (raiz / "sky_claw").rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            if isinstance(nodo.func, ast.Attribute) and nodo.func.attr == "execute_pipeline":
                callers.append((archivo.relative_to(raiz).as_posix(), nodo.lineno))
            if isinstance(nodo.func, ast.Name) and nodo.func.id == "SynthesisPipelineService":
                constructores.append(archivo.relative_to(raiz).as_posix())
    assert {archivo for archivo, _ in callers} == {"sky_claw/app/orchestrator/tool_strategies/execute_synthesis.py"}
    assert len(callers) == 2
    assert sorted(constructores) == [
        "sky_claw/app/orchestrator/dispatcher_dependencies.py",
        "sky_claw/app/orchestrator/orchestration_composition.py",
    ]
    servicio = raiz / "sky_claw/local/tools/synthesis_service.py"
    arbol = ast.parse(servicio.read_text(encoding="utf-8"))
    metodo = next(n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "execute_pipeline")
    locks = [
        n
        for n in ast.walk(metodo)
        if isinstance(n, ast.AsyncWith)
        and any(
            isinstance(i.context_expr, ast.Call)
            and isinstance(i.context_expr.func, ast.Name)
            and i.context_expr.func.id == "SnapshotTransactionLock"
            for i in n.items
        )
    ]
    assert len(locks) == 1
    llamadas = [n for n in ast.walk(locks[0]) if isinstance(n, ast.Call)]
    guard = next(n for n in llamadas if isinstance(n.func, ast.Attribute) and n.func.attr == "_entrada_bajo_bloqueo")
    assert ast.unparse(guard.args[0]) == "tx_lock"
    compartido = next(
        n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_entrada_bajo_bloqueo"
    )
    assert sum(isinstance(n, ast.Attribute) and n.attr == "_readiness_etapa6" for n in ast.walk(compartido)) == 1
    tx = next(n for n in llamadas if isinstance(n.func, ast.Attribute) and n.func.attr == "begin_transaction")
    assert guard.lineno < tx.lineno
    from sky_claw.app.agent.tools.synthesis_tools import TOOL_DEL_DISPATCHER
    from sky_claw.app.orchestrator.tool_strategies.execute_synthesis import ExecuteSynthesisPipelineStrategy

    assert TOOL_DEL_DISPATCHER == ExecuteSynthesisPipelineStrategy.name == "execute_synthesis_pipeline"


def test_captura_del_recibo_alterada_no_produce_falso_verde(tmp_path: Path) -> None:
    from sky_claw.local.tools.etapa6_testigos import AlmacenEnMemoria

    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    plugins = perfil / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    (perfil / "modlist.txt").write_text("", encoding="utf-8")
    game = tmp_path / "game"
    (game / "Data").mkdir(parents=True)
    parche = game / "Data" / "Bashed Patch, 0.esp"
    parche.write_bytes(b"parche")
    almacen = AlmacenEnMemoria()
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=parche)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=parche, testigo_previo=None, almacen=almacen
    )
    recibo = almacen.leer_recibo(clave)
    assert recibo is not None and recibo.captura is not None
    plugins.write_text("*ModDistinto.esp\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    recibo.captura["plugins.txt"] = plugins.read_bytes()
    estado = evaluar_etapa6(
        perfil=perfil,
        game=game,
        mo2=mo2,
        mods_dir=None,
        outputs_plugins=(),
        almacen=almacen,
        captura=capturar_perfil(perfil),
    )
    assert estado is not StageReadinessState.COMMITTED_FRESH


@pytest.mark.parametrize("corrupcion", ["json", "enlace"])
def test_almacen_corrupto_o_enlace_no_produce_evidencia(escenario, tmp_path: Path, corrupcion: str) -> None:
    almacen = escenario[4]
    ruta = almacen.ruta
    if corrupcion == "json":
        ruta.write_text("{", encoding="utf-8")
    else:
        real = tmp_path / "copia.json"
        ruta.rename(real)
        try:
            ruta.symlink_to(real)
        except (OSError, NotImplementedError):
            pytest.skip("el entorno no permite crear symlinks")
    assert _estado(escenario) is StageReadinessState.MISSING


def test_paridad_ast_gui_supervisor_agente_comparten_dispatcher() -> None:
    """Congela cada enlace de la ruta GUI → supervisor ← agente al servicio guardado."""
    import ast

    raiz = Path(__file__).resolve().parents[1]
    esperadas = {
        "sky_claw/app_context.py": "supervisor.dispatch_tool(TOOL_DEL_DISPATCHER, payload)",
        "sky_claw/app/gui/_bootloader.py": "ctx.publicar_entrada_de_synthesis(supervisor)",
        "sky_claw/app/orchestrator/supervisor.py": "self._tool_dispatcher.dispatch(tool_name, payload_dict)",
    }
    for archivo, llamada in esperadas.items():
        arbol = ast.parse((raiz / archivo).read_text(encoding="utf-8"))
        coincidencias = [n for n in ast.walk(arbol) if isinstance(n, ast.Call) and ast.unparse(n) == llamada]
        assert len(coincidencias) == 1, archivo
    arbol_dispatcher = ast.parse((raiz / "sky_claw/app/orchestrator/tool_dispatcher.py").read_text(encoding="utf-8"))
    registro = [
        n
        for n in ast.walk(arbol_dispatcher)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "ExecuteSynthesisPipelineStrategy"
    ]
    assert len(registro) == 1


def test_modlist_ausente_con_ganador_en_data_es_fresco(tmp_path: Path) -> None:
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "Default"
    perfil.mkdir(parents=True)
    plugins = perfil / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    game = tmp_path / "game"
    parche = game / "Data" / "Bashed Patch, 0.esp"
    parche.parent.mkdir(parents=True)
    parche.write_bytes(b"parche")
    almacen = AlmacenJSON(tmp_path / "estado" / "etapa6_testigos.json")
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=parche)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=parche, testigo_previo=None, almacen=almacen
    )
    assert (
        evaluar_etapa6(
            perfil=perfil,
            game=game,
            mo2=mo2,
            mods_dir=None,
            outputs_plugins=(),
            almacen=almacen,
            captura=capturar_perfil(perfil),
        )
        is StageReadinessState.COMMITTED_FRESH
    )


def test_error_de_enlace_al_evaluar_deja_warning_con_ruta(escenario, monkeypatch, caplog) -> None:
    from sky_claw.local.tools import stage_readiness

    def fallar(_perfil):
        raise OSError("enlace inseguro: /ruta/perfil")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)
    assert _estado(escenario) is StageReadinessState.STALE
    assert "/ruta/perfil" in caplog.text and "enlace inseguro" in caplog.text


def test_enlace_en_ancestro_del_ganador_deja_warning_con_ruta(escenario, monkeypatch, caplog) -> None:
    from sky_claw.local.tools import stage_readiness

    enlace = escenario[3].parent
    detectar = stage_readiness.link_kind_or_raise
    monkeypatch.setattr(
        stage_readiness, "link_kind_or_raise", lambda ruta: "junction" if ruta == enlace else detectar(ruta)
    )
    assert _estado(escenario) is StageReadinessState.STALE
    assert str(enlace) in caplog.text and "enlace" in caplog.text


def test_el_guard_usa_modlist_capturada_sin_lector_de_disco(escenario, monkeypatch) -> None:
    from sky_claw.local.mo2 import vfs_attestation

    def prohibir_lectura(_ruta):
        raise AssertionError("el guard no debe releer modlist desde disco")

    monkeypatch.setattr(vfs_attestation, "read_enabled_mods", prohibir_lectura)
    assert _estado(escenario) is StageReadinessState.COMMITTED_FRESH


def test_error_de_programacion_en_evaluacion_se_registra(escenario, monkeypatch, caplog) -> None:
    from sky_claw.local.tools import stage_readiness

    def fallar(_perfil):
        raise ValueError("fallo interno de prueba")

    monkeypatch.setattr(stage_readiness, "capturar_perfil", fallar)
    assert _estado(escenario) is StageReadinessState.STALE
    assert "fallo interno de prueba" in caplog.text


@pytest.mark.parametrize(
    "contenido",
    [b"\xef\xbb\xbf+Mayor\r\n# comentario\r\n+Menor\n-Desactivado\n", b"+x\n+X\n", b"sin-prefijo\n", b"+\xff\n"],
)
def test_parser_de_captura_conserva_la_semantica_del_lector(tmp_path: Path, contenido: bytes) -> None:
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes, read_enabled_mods

    modlist = tmp_path / "modlist.txt"
    modlist.write_bytes(contenido)
    try:
        esperado = read_enabled_mods(modlist)
    except VfsAttestationError:
        with pytest.raises(VfsAttestationError):
            parsear_modlist_bytes(contenido)
    else:
        assert parsear_modlist_bytes(contenido) == esperado
