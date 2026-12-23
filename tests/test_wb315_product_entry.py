"""La entrada operativa usa el servicio compartido y admite sólo la VM privada."""

import ast
import asyncio
import json
import os
import pathlib
import runpy
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab


@pytest.mark.parametrize(
    "drift",
    [
        "valid",
        "other-config-dir",
        "legacy",
        "not-isolated",
        "registry-alias",
        "reserva-alias",
        "reserva-sidecar",
        "sqlite-sidecar-alias",
        "broker-guard-alias",
    ],
)
def test_guard_completo_con_toml_privado_y_bases_de_config_consistentes(tmp_path, monkeypatch, drift):
    from sky_claw.app.modes.stage6_mode import validate_stage6_entry
    from sky_claw.config import Config
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id

    root = tmp_path / "wb315-rc-entry"
    controller = root / "controller"
    mo2 = root / "instances" / str(uuid.uuid4()) / "mo2"
    game = root / "runs" / mo2.parent.name / "game"
    mo2.mkdir(parents=True)
    (mo2 / "portable.txt").touch()
    game.mkdir(parents=True)
    cfg = controller / "home/.sky_claw/config.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        "\n".join(
            f"{k} = {json.dumps(str(v))}"
            for k, v in {"mo2_root": mo2, "skyrim_path": game, "install_dir": root / "tools"}.items()
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(controller)
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_FILE", cfg)
    monkeypatch.setattr(
        Config, "DEFAULT_CONFIG_DIR", cfg.parent if drift != "other-config-dir" else tmp_path / "foreign"
    )
    for key, folder in {
        "HOME": "home",
        "USERPROFILE": "home",
        "APPDATA": "roaming",
        "LOCALAPPDATA": "local",
        "TEMP": "temp",
        "TMP": "temp",
    }.items():
        monkeypatch.setenv(key, str(controller / folder))
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    monkeypatch.setenv("SKYCLAW_ISOLATED", "0" if drift == "not-isolated" else "1")
    if drift == "legacy":
        (controller / "sky_claw_config.json").write_text("{}")
    registry = controller / "registry.db"
    coordination = cfg.parent / "state/locks"
    if drift == "reserva-alias":
        registry = coordination.parent / "load_order/locks.db"
    if drift == "reserva-sidecar":
        destino = coordination.parent / "load_order"
        destino.mkdir(parents=True)
        protected = tmp_path / "ajeno"
        protected.write_bytes(b"protegido")
        os.link(protected, destino / "locks.db-journal")
    if drift == "registry-alias":
        registry = coordination / "locks.db"
    if drift == "sqlite-sidecar-alias":
        coordination.mkdir(parents=True)
        protected = tmp_path / "outside-coordination.db"
        protected.write_bytes(b"protegido")
        os.link(protected, coordination / "journal.db-wal")
    if drift == "broker-guard-alias":
        instance_id = vfs_instance_id(mo2)
        broker_dir = cfg.parent / "vfs_bridge" / instance_id
        broker_dir.mkdir(parents=True)
        protected = tmp_path / "outside-broker.guard"
        protected.write_bytes(b"protegido")
        os.link(protected, broker_dir / f".{instance_id}.guard")
    argv = [
        "--mode",
        "stage6",
        "--profile",
        "WB315RC",
        "--mo2-root",
        str(mo2),
        "--skyrim-path",
        str(game),
        "--db-path",
        str(registry),
        "--staging-dir",
        str(root / "downloads"),
        "--install-dir",
        str(root / "tools"),
    ]
    if drift == "valid":
        validate_stage6_entry(argv)
    else:
        with pytest.raises(ValueError):
            validate_stage6_entry(argv)
    if drift in {"sqlite-sidecar-alias", "broker-guard-alias", "reserva-sidecar"}:
        assert protected.read_bytes() == b"protegido"


def test_parser_no_admite_alias_que_saltee_el_fence_y_consumo_de_fase():
    from sky_claw.__main__ import _parse_args

    with pytest.raises(SystemExit):
        _parse_args(["--mod", "stage6"])
    assert _parse_args(["--mode", "stage6", "verificar"]).command == "verificar"


@pytest.mark.parametrize("key", ["mo2_root", "skyrim_path", "install_dir"])
def test_config_efectiva_no_puede_redirigir_startup_fuera_del_binding(tmp_path, key):
    from sky_claw.app.modes.stage6_mode import validate_stage6_config

    data = tmp_path / "instances" / str(uuid.uuid4()) / "mo2"
    root = data.parent.parent.parent
    args = SimpleNamespace(
        mode="stage6", mo2_root=data, skyrim_path=root / "runs" / data.parent.name / "game", install_dir=root / "tools"
    )
    config = {"mo2_root": str(data), "skyrim_path": str(args.skyrim_path), "install_dir": str(args.install_dir)}
    data.mkdir(parents=True)
    (data / "portable.txt").touch()
    args.skyrim_path.mkdir(parents=True)
    config[key] = str(tmp_path.parent / "foreign")
    with pytest.raises(ValueError):
        validate_stage6_config(config, root / "controller/home/.sky_claw/config.toml", args)
    source = pathlib.Path("sky_claw/app_context.py").read_text(encoding="utf-8")
    assert source.index("validate_stage6_config(local_cfg") < source.index("if local_cfg.mo2_root and")


def test_instancia_ausente_no_habilita_autodeteccion_de_startup(tmp_path):
    from sky_claw.app.modes.stage6_mode import validate_stage6_config

    data = tmp_path / "instances" / str(uuid.uuid4()) / "mo2"
    root = data.parent.parent.parent
    args = SimpleNamespace(
        mode="stage6", mo2_root=data, skyrim_path=root / "runs" / data.parent.name / "game", install_dir=root / "tools"
    )
    config = {"mo2_root": str(data), "skyrim_path": str(args.skyrim_path), "install_dir": str(args.install_dir)}
    with pytest.raises(ValueError, match="preparad"):
        validate_stage6_config(config, root / "controller/home/.sky_claw/config.toml", args)


@pytest.mark.parametrize("field", ["install_root", "data_root", "mods_dir"])
def test_raices_resueltas_del_ini_no_pueden_redirigir_el_binding(tmp_path, field):
    from sky_claw.app.modes.stage6_mode import validate_stage6_roots

    data = tmp_path / "mo2"
    roots = SimpleNamespace(install_root=data, data_root=data, mods_dir=data / "mods")
    setattr(roots, field, tmp_path / "foreign")
    with pytest.raises(ValueError):
        validate_stage6_roots(roots, SimpleNamespace(mode="stage6", mo2_root=data))


def test_appcontext_conecta_backend_con_journal_abierto_y_recursos_compartidos():
    source = pathlib.Path("sky_claw/app_context.py").read_text(encoding="utf-8")
    assert source.index("await self._await_startup(journal.open())") < source.index(
        "self.wrye_bash_service = WryeBashPipelineService("
    )
    tree = ast.parse(source)
    calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "PreparedWryeBackend"
    ]
    assert len(calls) == 1
    kwargs = {k.arg: ast.unparse(k.value) for k in calls[0].keywords}
    assert {k: kwargs[k] for k in ("broker", "lock_manager", "snapshot_manager", "journal")} == {
        "broker": "broker",
        "lock_manager": "lock_manager",
        "snapshot_manager": "snapshot_manager",
        "journal": "journal",
    }


def test_entrada_rechaza_host_antes_de_config_y_logging():
    from sky_claw.app.modes.stage6_mode import validate_stage6_entry

    with pytest.raises(ValueError):
        validate_stage6_entry(["--mode", "stage6", "--mo2-root", "C:/MO2"])
    source = pathlib.Path("sky_claw/__main__.py").read_text(encoding="utf-8")
    assert source.index("validate_stage6_entry(sys.argv[1:])") < source.index(
        "from sky_claw.app_context import AppContext"
    )
    main = source[source.index("def main(") :]
    assert main.index("validate_stage6_entry(effective_argv)") < main.index("setup_logging(")


def test_rechazo_de_entrada_stage6_sale_sin_excepcion_no_manejada(monkeypatch, capsys):
    entrada = pathlib.Path("sky_claw/__main__.py").resolve()
    monkeypatch.setattr(sys, "argv", [str(entrada), "--mode", "stage6", "--mo2-root", "C:/MO2"])

    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(entrada), run_name="__main__")

    assert error.value.code == 1
    assert "stage6 requiere rutas privadas" in capsys.readouterr().err


def test_las_dos_aperturas_de_locks_de_appcontext_usan_el_descriptor_d01(tmp_path):
    fuente = pathlib.Path("sky_claw/app_context.py")
    arbol = ast.parse(fuente.read_text(encoding="utf-8"))
    clase = next(
        nodo for nodo in arbol.body if isinstance(nodo, ast.ClassDef) and nodo.name == "_BaseDeCoordinacionDurable"
    )
    namespace = {"pathlib": pathlib}
    exec(compile(ast.Module(body=[clase], type_ignores=[]), str(fuente), "exec"), namespace)
    base = namespace["_BaseDeCoordinacionDurable"]()
    base._sustituto = tmp_path

    aperturas = [
        nodo.value
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.keyword)
        and nodo.arg == "db_path"
        and any(isinstance(n, ast.Constant) and n.value == "locks.db" for n in ast.walk(nodo.value))
        and any(isinstance(n, ast.Name) and n.id == "_LOCK_STAGING_DIR" for n in ast.walk(nodo.value))
    ]
    assert len(aperturas) == 2
    for expresion in aperturas:
        ruta = eval(compile(ast.Expression(expresion), str(fuente), "eval"), {"_LOCK_STAGING_DIR": base})
        assert ruta == tmp_path / "locks.db"


async def test_entrada_operativa_reutiliza_pipeline_y_no_cambia_perfil(tmp_path, monkeypatch):
    from sky_claw.app.modes.stage6_mode import _orden_directa_del_operador, run_stage6

    root = tmp_path / "wb315-rc-private"
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    run_id = str(uuid.uuid4())
    mo2 = root / "instances" / run_id / "mo2"
    mo2.mkdir(parents=True)
    service = SimpleNamespace(
        ejecutar_fase_asistida=AsyncMock(
            return_value={
                "success": False,
                "message": "",
                "build_success": True,
                "pendiente": True,
            }
        )
    )
    ctx = SimpleNamespace(wrye_bash_service=service, mo2_profile="WB315RC", mo2=SimpleNamespace(data_root=mo2))
    args = SimpleNamespace(command="preparar", mo2_root=mo2)
    # Adaptador y publicación reales sobre el laboratorio temporal.
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    result = await run_stage6(ctx, args)
    service.ejecutar_fase_asistida.assert_awaited_once_with(
        profile="WB315RC",
        fase="preparar",
        validate_limit=True,
        testigo_previo=None,
        # El modo se escribe a mano en la VM admitida: esa orden ES la aprobación, no hay a quién preguntarle.
        aprobar_construccion=_orden_directa_del_operador,
    )
    assert await _orden_directa_del_operador("WB315RC") is None
    assert result["build_success"] is True and result["success"] is False
    assert json.loads((root / "reports" / run_id / "operator-result.json").read_bytes()) == result


async def test_entrada_no_crea_recibos_ni_despacha_si_contexto_cambia_instancia(tmp_path):
    from sky_claw.app.modes.stage6_mode import run_stage6

    foreign = tmp_path / "foreign/instances" / str(uuid.uuid4()) / "mo2"
    service = SimpleNamespace(ejecutar_fase_asistida=AsyncMock(return_value={"success": False, "message": ""}))
    ctx = SimpleNamespace(wrye_bash_service=service, mo2_profile="WB315RC", mo2=SimpleNamespace(data_root=foreign))
    with pytest.raises(ValueError):
        await run_stage6(ctx, SimpleNamespace(command="preparar", mo2_root=tmp_path / "selected/mo2"))
    assert not (tmp_path / "foreign").exists()
    service.ejecutar_fase_asistida.assert_not_awaited()


@pytest.mark.parametrize("archive_fails", [False, True])
async def test_respuesta_anterior_se_conserva_antes_de_dispatch_o_error(tmp_path, monkeypatch, archive_fails):
    from sky_claw.app.modes import stage6_mode

    root = tmp_path / "wb315-rc-history"
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    run_id = str(uuid.uuid4())
    data = root / "instances" / run_id / "mo2"
    receipt = root / "reports" / run_id / "operator-result.json"
    receipt.parent.mkdir(parents=True)
    original = b'{"success": false, "message": "recibo previo que no debe perderse"}'
    receipt.write_bytes(original)
    service = SimpleNamespace(
        ejecutar_fase_asistida=AsyncMock(return_value={"success": False, "message": "backend error"})
    )
    ctx = SimpleNamespace(wrye_bash_service=service, mo2_profile="WB315RC", mo2=SimpleNamespace(data_root=data))
    args = SimpleNamespace(command="preparar", mo2_root=data)
    if archive_fails:

        def denied(*args):
            raise PermissionError("archivo histórico no disponible")

        monkeypatch.setattr(stage6_mode, "_archive_operator_receipt", denied, raising=False)
        with pytest.raises(PermissionError):
            await stage6_mode.run_stage6(ctx, args)
        assert receipt.read_bytes() == original
        service.ejecutar_fase_asistida.assert_not_awaited()
    else:
        await stage6_mode.run_stage6(ctx, args)
        history = list((root / "operator-history" / run_id).glob("*.json"))
        assert len(history) == 2 and any(p.read_bytes() == original for p in history)
        assert json.loads(receipt.read_bytes())["message"] == "backend error"


async def test_dos_wrappers_concurrentes_conservan_cada_respuesta(tmp_path, monkeypatch):
    from sky_claw.app.modes.stage6_mode import run_stage6

    root = tmp_path / "wb315-rc-concurrent"
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    monkeypatch.setattr(lab, "admit", lambda root, **kwargs: root)
    run_id = str(uuid.uuid4())
    data = root / "instances" / run_id / "mo2"
    receipt = root / "reports" / run_id / "operator-result.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text('{"success":false,"message":"previous"}')
    entered, both, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = 0

    async def backend(**kwargs):
        nonlocal calls
        calls += 1
        own = calls
        if own == 1:
            entered.set()
            await both.wait()
        else:
            both.set()
            await release.wait()
        return {"success": False, "message": "response-" + str(own)}

    ctx = SimpleNamespace(
        wrye_bash_service=SimpleNamespace(ejecutar_fase_asistida=backend),
        mo2_profile="WB315RC",
        mo2=SimpleNamespace(data_root=data),
    )
    args = SimpleNamespace(command="preparar", mo2_root=data)
    first = asyncio.create_task(run_stage6(ctx, args))
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 10)
        second = asyncio.create_task(run_stage6(ctx, args))
        await asyncio.wait_for(first, 10)
        release.set()
        await asyncio.wait_for(second, 10)
        stored = {json.loads(p.read_bytes())["message"] for p in (root / "operator-history" / run_id).glob("*.json")}
        assert {"previous", "response-1", "response-2"} <= stored
    finally:
        both.set()
        release.set()
        await asyncio.gather(first, *([second] if second is not None else []), return_exceptions=True)


@pytest.mark.parametrize("argv", [["--mode"], ["--mode", "stage6", "--mo2-root"], ["--profile"]])
def test_el_gate_de_stage6_no_sale_del_proceso_con_un_argv_roto(argv):
    """Regresión: con un argv que argparse no puede leer, el gate salía con SystemExit(2) FUERA del try de main()
    (y al importar el módulo), saltándose el manejo de errores. Un argv roto no declara stage6: lo informa el parser
    principal."""
    from sky_claw.app.modes.stage6_mode import validate_stage6_entry

    assert validate_stage6_entry(argv) is None
