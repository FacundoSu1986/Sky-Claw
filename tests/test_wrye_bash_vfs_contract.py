"""Contrato experimental cerrado de WB315 bajo USVFS, sin ejecutar el motor."""

from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
import struct
from dataclasses import replace

import pytest

from sky_claw.local.mo2 import wrye_bash_handler as handler
from sky_claw.local.mo2.vfs_attestation import VfsAttestationChallenge
from sky_claw.local.mo2.vfs_contracts import VfsJob
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.mo2.vfs_worker import VfsProcessOutcome
from sky_claw.local.mo2.wrye_bash_contract import (
    MERGER_SHA256,
    SIDECAR_VERSION,
    validate_wrye_launch,
    validate_wrye_payload,
    verify_wrye_result,
)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def _esp(payload=b"LVLO"):
    header = b"HEDR" + struct.pack("<HfII", 12, 1.71, 1, 0x800)
    record = b"LVLI" + struct.pack("<I", len(payload)) + b"\0" * 4 + struct.pack("<I", 1) + b"\0" * 8 + payload
    group = b"GRUP" + struct.pack("<I", 24 + len(record)) + b"LVLI" + b"\0" * 12 + record
    return b"TES4" + struct.pack("<I", len(header)) + b"\0" * 16 + header + group


@pytest.fixture
def laboratorio(tmp_path, monkeypatch):
    from sky_claw.local.mo2 import wrye_bash_contract

    merger_hash = hashlib.sha256(b"merger sintetico").hexdigest()
    monkeypatch.setattr(wrye_bash_contract, "MERGER_SHA256", merger_hash)
    monkeypatch.setattr(__import__(__name__, fromlist=["MERGER_SHA256"]), "MERGER_SHA256", merger_hash)
    lab = tmp_path / "lab"
    install = lab / "MO2"
    bundle = lab / "bundle"
    runs = lab / "runs"
    run = runs / "98bd11ef-1ff4-4e7c-936c-7434f1bc68c1"
    pin = install / "plugins/skyclaw_bridge/wb315-pin.json"
    for path in (
        install / "mods",
        install / "overwrite",
        install / "profiles/LAB",
        pin.parent,
        bundle,
        run / "game/Data",
        run / "personal",
        run / "local",
    ):
        path.mkdir(parents=True, exist_ok=True)
    (bundle / "SkyClawWB315LL.exe").write_bytes(b"MZ-falso-no-ejecutar")
    (install / "ModOrganizer.ini").write_text("[General]\nselected_profile=LAB\n", encoding="utf-8")
    (bundle / "fuente.py").write_text("# fuente del experimento", encoding="utf-8")
    baseline = lab / "baseline.esp"
    baseline.write_bytes(_esp())
    (run / "game/Data/Skyrim.esm").write_bytes(b"entrada")
    merger = run / "Mopy/bash/patcher/patchers/mergers.py"
    merger.parent.mkdir(parents=True)
    merger.write_bytes(b"merger sintetico")
    (run / "Mopy/bash.ini").write_text("[General]\nsBashModData=privado\n", encoding="utf-8")
    for relative, content in {
        "sources/Mopy/bash/patcher/patchers/mergers.py": b"merger sintetico",
        "sources/Mopy/bash/otra_fuente.py": b"fuente",
        "sources/Mopy/recurso.dat": b"resource",
        "sources/ll315/build.py": b"adapter",
    }.items():
        source = bundle / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(content)
        target = run / (
            relative.removeprefix("sources/")
            if relative.startswith("sources/Mopy/")
            else "adapter/" + relative.removeprefix("sources/")
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    config = {
        "schema": 1,
        "game_path": str(run / "game"),
        "personal_path": str(run / "personal"),
        "local_appdata_path": str(run / "local"),
        "patch_name": "Bashed Patch, 0.esp",
        "patchers": {"Leveled Lists": {"enabled": True, "sources": [{"plugin": "Skyrim.esm", "tags": []}]}},
    }
    _json(run / "manifest.json", config)
    request = {
        "schema": 1,
        "run_id": run.name,
        "profile": "LAB",
        "profile_fingerprint": "a" * 64,
        "manifest_sha256": _sha(run / "manifest.json"),
        "load_order": ["Skyrim.esm"],
        "inputs_sha256": {"Skyrim.esm": _sha(run / "game/Data/Skyrim.esm")},
        "output_root": str(install / "overwrite"),
    }
    _json(run / "bridge-request.json", request)
    catalog = {
        "schema": 1,
        "laboratory": True,
        "sidecar_version": SIDECAR_VERSION,
        "lab_root": str(lab),
        "bundle_root": str(bundle),
        "inventory": {p.relative_to(bundle).as_posix(): _sha(p) for p in bundle.rglob("*") if p.is_file()},
        "runs_root": str(runs),
        "profile": "LAB",
        "baseline_path": str(baseline),
        "baseline_sha256": _sha(baseline),
    }
    _json(pin, catalog)
    job = VfsJob(
        protocol_version=1,
        job_id=run.name,
        instance_id="instancia",
        profile="LAB",
        tool_id="wrye_bash",
        payload={
            "run_root": str(run),
            "request_sha256": _sha(run / "bridge-request.json"),
            "expected_plugins": ["Skyrim.esm"],
        },
        timeout_seconds=30,
        expected_fingerprint="a" * 64,
        mutation_targets=(
            run,
            install / "overwrite",
            install / "mods",
            install / "profiles/LAB",
            install / "ModOrganizer.ini",
        ),
    )
    challenge = VfsAttestationChallenge("LAB", "canary", pathlib.PurePosixPath("canary"), "b" * 64, "a" * 64)
    manifest = VfsWorkerManifest(
        job=job,
        challenge=challenge,
        data_root=install,
        install_root=install,
        virtual_data_dir=run / "game/Data",
        descriptor_path=lab / "descriptor.json",
    )
    return manifest, pin, run, bundle


def _resultado(manifest, *, contenido=None):
    run = pathlib.Path(manifest.job.payload["run_root"])
    output = manifest.data_root / "overwrite"
    for path in (run / "game/Data/Bashed Patch, 0.esp", output / "Bashed Patch, 0.esp"):
        path.write_bytes(_esp() if contenido is None else contenido)
    request = json.loads((run / "bridge-request.json").read_text())
    audit = {"path": str(run / "audit.json"), "events_count": 5, "violations": []}
    result = {
        "schema": 1,
        "sidecar_version": SIDECAR_VERSION,
        "success": True,
        "message": "",
        "engine": "v315",
        "run_id": manifest.job.job_id,
        "profile": "LAB",
        "profile_fingerprint": "a" * 64,
        "request_sha256": manifest.job.payload["request_sha256"],
        "merger_sha256": MERGER_SHA256,
        "patchers": ["LeveledListsPatcher"],
        "config": {"ListsMerger": {"sources": {"Skyrim.esm": []}, "remove_empty_sublists": False}},
        "load_order": request["load_order"],
        "inputs_sha256": request["inputs_sha256"],
        "artifact": {
            "virtual_path": str(run / "game/Data/Bashed Patch, 0.esp"),
            "physical_path": str(output / "Bashed Patch, 0.esp"),
            "size": (output / "Bashed Patch, 0.esp").stat().st_size,
            "sha256": _sha(output / "Bashed Patch, 0.esp"),
        },
        "audit": audit,
        "imports_path": str(run / "imports.json"),
    }
    _json(run / "audit.json", audit)
    _json(run / "imports.json", ["sys", "bash.patcher.patchers.mergers"])
    _json(run / "result.json", result)
    return result


@pytest.mark.parametrize("extra", ["argv", "executable", "env", "shell", "script"])
def test_payload_rechaza_cualquier_capacidad_extra(extra):
    with pytest.raises(ValueError):
        validate_wrye_payload(
            {"run_root": "C:/lab/run", "request_sha256": "a" * 64, "expected_plugins": ["Skyrim.esm"], extra: "intruso"}
        )


@pytest.mark.parametrize(
    "plugins", [[], ["a.esp", "A.esp"], ["../a.esp"], ["a.esp:b"], ["NUL.esp"], ["Bashed Patch, 0.esp"]]
)
def test_payload_rechaza_plugins_inseguros(plugins):
    with pytest.raises(ValueError):
        validate_wrye_payload({"run_root": "C:/lab/run", "request_sha256": "a" * 64, "expected_plugins": plugins})


def test_lanzamiento_cierra_argumentos_y_destino(laboratorio):
    manifest, _, run, bundle = laboratorio
    launch = validate_wrye_launch(manifest)
    assert launch.executable == bundle / "SkyClawWB315LL.exe"
    assert launch.arguments == ("--run-root", str(run))
    assert launch.cwd == run
    assert launch.output_root == manifest.data_root / "overwrite"


@pytest.mark.parametrize(
    "alteracion",
    [
        "sin_pin",
        "perfil",
        "exe",
        "fuente",
        "extra_bundle",
        "baseline",
        "config",
        "request",
        "input",
        "input_ausente",
        "target_extra",
        "target_ausente",
        "run_fuera",
        "result_previo",
    ],
)
def test_preflight_rechaza_toda_la_familia_de_drift(laboratorio, alteracion):
    manifest, pin, run, bundle = laboratorio
    if alteracion == "sin_pin":
        pin.unlink()
    elif alteracion == "perfil":
        manifest = replace(manifest, job=replace(manifest.job, profile="OTRO"))
    elif alteracion in {"exe", "fuente", "extra_bundle"}:
        (
            bundle / {"exe": "SkyClawWB315LL.exe", "fuente": "fuente.py", "extra_bundle": "extra.py"}[alteracion]
        ).write_bytes(b"drift")
    elif alteracion == "baseline":
        (pin.parents[3] / "baseline.esp").write_bytes(b"drift")
    elif alteracion == "config":
        (run / "manifest.json").write_text("{}")
    elif alteracion == "request":
        (run / "bridge-request.json").write_text("{}")
    elif alteracion == "input":
        (run / "game/Data/Skyrim.esm").write_bytes(b"drift")
    elif alteracion == "input_ausente":
        (run / "game/Data/Skyrim.esm").unlink()
    elif alteracion == "target_extra":
        manifest = replace(
            manifest, job=replace(manifest.job, mutation_targets=(*manifest.job.mutation_targets, run / "extra"))
        )
    elif alteracion == "target_ausente":
        manifest = replace(manifest, job=replace(manifest.job, mutation_targets=(run,)))
    elif alteracion == "run_fuera":
        manifest = replace(
            manifest, job=replace(manifest.job, payload={**manifest.job.payload, "run_root": str(run.parent)})
        )
    elif alteracion == "result_previo":
        (run / "result.json").write_text("{}")
    with pytest.raises((ValueError, OSError)):
        validate_wrye_launch(manifest)


def test_resultado_solo_acepta_paridad_semantica(laboratorio):
    manifest, _, _, _ = laboratorio
    launch = validate_wrye_launch(manifest)
    _resultado(manifest)
    assert verify_wrye_result(launch, manifest)["semantic_comparison"] == "PASS"


@pytest.mark.parametrize(
    "alteracion",
    [
        "false",
        "engine",
        "run",
        "config",
        "hash",
        "audit",
        "gui",
        "corrupto",
        "vacio",
        "sin_merge",
        "exe",
        "input",
        "request",
        "catalogo",
        "baseline",
    ],
)
def test_resultado_falla_cerrado_ante_evidencia_invalida(laboratorio, alteracion):
    manifest, pin, run, bundle = laboratorio
    launch = validate_wrye_launch(manifest)
    result = _resultado(
        manifest, contenido={"corrupto": b"falso", "vacio": b"", "sin_merge": _esp(b"DISTINTO")}.get(alteracion)
    )
    if alteracion == "false":
        result["success"] = False
    elif alteracion == "engine":
        result["engine"] = "v999"
    elif alteracion == "run":
        result["run_id"] = "otro"
    elif alteracion == "config":
        result["config"] = {}
    elif alteracion == "hash":
        result["artifact"]["sha256"] = "0" * 64
    elif alteracion == "audit":
        _json(run / "audit.json", {"path": str(run / "audit.json"), "events_count": 5, "violations": ["subprocess"]})
    elif alteracion == "gui":
        _json(run / "imports.json", ["wx.core"])
    elif alteracion == "exe":
        (bundle / "SkyClawWB315LL.exe").write_bytes(b"drift")
    elif alteracion == "input":
        (run / "game/Data/Skyrim.esm").write_bytes(b"drift")
    elif alteracion == "request":
        (run / "bridge-request.json").write_text("{}")
    elif alteracion == "catalogo":
        catalog = json.loads(pin.read_text())
        catalog["profile"] = "OTRO"
        _json(pin, catalog)
    elif alteracion == "baseline":
        (pin.parents[3] / "baseline.esp").write_bytes(b"drift")
    _json(run / "result.json", result)
    with pytest.raises((ValueError, OSError)):
        verify_wrye_result(launch, manifest)


async def test_handler_rechaza_antes_de_spawn_y_conserva_argv(laboratorio, monkeypatch):
    manifest, pin, run, _ = laboratorio
    llamadas = []

    async def runner(spec, *, event_sink):
        llamadas.append(spec)
        _resultado(manifest)
        return VfsProcessOutcome(0, "stdout", "stderr", 0.1)

    monkeypatch.setattr(handler, "run_brokered_process", runner)
    result = await handler.wrye_bash_session_handler(manifest, object())
    assert result.success and result.message == ""
    assert llamadas[0].arguments == ("--run-root", str(run))
    assert result.outputs == manifest.job.mutation_targets
    pin.unlink()
    result = await handler.wrye_bash_session_handler(manifest, object())
    assert not result.success
    assert len(llamadas) == 1


async def test_handler_exit_cero_no_oculta_json_false(laboratorio, monkeypatch):
    manifest, _, run, _ = laboratorio

    async def runner(spec, *, event_sink):
        result = _resultado(manifest)
        result["success"] = False
        _json(run / "result.json", result)
        return VfsProcessOutcome(0, "", "", 0.1)

    monkeypatch.setattr(handler, "run_brokered_process", runner)
    assert not (await handler.wrye_bash_session_handler(manifest, object())).success


async def test_cancelacion_se_propaga_al_lifecycle_comun(laboratorio, monkeypatch):
    manifest, _, _, _ = laboratorio

    async def runner(spec, *, event_sink):
        raise asyncio.CancelledError

    monkeypatch.setattr(handler, "run_brokered_process", runner)
    with pytest.raises(asyncio.CancelledError):
        await handler.wrye_bash_session_handler(manifest, object())


@pytest.mark.parametrize(
    "alteracion",
    [
        "merger",
        "directorio_extra",
        "directorio_reparse",
        "archivo_reparse",
        "request_duplicado",
        "fuentes_no_activas",
        "targets_solapados",
        "output_externo",
    ],
)
def test_preflight_cierra_paths_y_config_completos(laboratorio, alteracion, monkeypatch):
    from types import SimpleNamespace

    manifest, pin, run, bundle = laboratorio
    if alteracion == "merger":
        (run / "Mopy/bash/patcher/patchers/mergers.py").write_bytes(b"drift")
    elif alteracion == "directorio_extra":
        (bundle / "extra_vacio").mkdir()
    elif alteracion in {"directorio_reparse", "archivo_reparse"}:
        destino = bundle if alteracion == "directorio_reparse" else bundle / "fuente.py"
        original = pathlib.Path.lstat

        def lstat(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path == destino:
                return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=0x400)
            return result

        monkeypatch.setattr(pathlib.Path, "lstat", lstat)
    elif alteracion == "request_duplicado":
        request_path = run / "bridge-request.json"
        request_path.write_text('{"schema":1,"schema":1}')
        manifest = replace(
            manifest, job=replace(manifest.job, payload={**manifest.job.payload, "request_sha256": _sha(request_path)})
        )
    elif alteracion == "fuentes_no_activas":
        config_path = run / "manifest.json"
        config = json.loads(config_path.read_text())
        config["patchers"]["Leveled Lists"]["sources"][0]["plugin"] = "Intruso.esp"
        _json(config_path, config)
        request_path = run / "bridge-request.json"
        request = json.loads(request_path.read_text())
        request["manifest_sha256"] = _sha(config_path)
        _json(request_path, request)
        manifest = replace(
            manifest, job=replace(manifest.job, payload={**manifest.job.payload, "request_sha256": _sha(request_path)})
        )
    elif alteracion == "targets_solapados":
        catalog = json.loads(pin.read_text())
        catalog["runs_root"] = str(manifest.data_root / "overwrite")
        _json(pin, catalog)
    elif alteracion == "output_externo":
        request_path = run / "bridge-request.json"
        request = json.loads(request_path.read_text())
        request["output_root"] = str(pin.parents[3])
        _json(request_path, request)
        manifest = replace(
            manifest, job=replace(manifest.job, payload={**manifest.job.payload, "request_sha256": _sha(request_path)})
        )
    with pytest.raises((ValueError, OSError)):
        validate_wrye_launch(manifest)


@pytest.mark.parametrize("nombre", ["audit.json", "imports.json"])
def test_cualquier_metadata_previa_impide_lanzar(laboratorio, nombre):
    manifest, _, run, _ = laboratorio
    (run / nombre).write_text("{}")
    with pytest.raises(ValueError):
        validate_wrye_launch(manifest)


@pytest.mark.parametrize(
    "alteracion", ["merger", "config_tipo", "size_bool", "json_grande", "artifact_path", "virtual_diferente"]
)
def test_postflight_revalida_fuente_y_tipos_de_evidencia(laboratorio, alteracion):
    manifest, _, run, _ = laboratorio
    launch = validate_wrye_launch(manifest)
    result = _resultado(manifest)
    if alteracion == "merger":
        (run / "Mopy/bash/patcher/patchers/mergers.py").write_bytes(b"drift")
    elif alteracion == "config_tipo":
        result["config"]["ListsMerger"]["remove_empty_sublists"] = 0
    elif alteracion == "size_bool":
        result["artifact"]["size"] = True
    elif alteracion == "artifact_path":
        result["artifact"]["physical_path"] = str(run / "otro.esp")
    elif alteracion == "virtual_diferente":
        (run / "game/Data/Bashed Patch, 0.esp").write_bytes(_esp(b"OTRO"))
    _json(run / "result.json", result)
    if alteracion == "json_grande":
        (run / "result.json").write_bytes(b" " * 65536)
    with pytest.raises((ValueError, OSError)):
        verify_wrye_result(launch, manifest)


@pytest.mark.parametrize("alteracion", ["copia_fuente", "copia_resource", "adapter", "python_extra"])
def test_todas_las_copias_efectivas_del_bundle_quedan_fijadas(laboratorio, alteracion):
    manifest, _, run, _ = laboratorio
    launch = validate_wrye_launch(manifest)
    path = {
        "copia_fuente": "Mopy/bash/otra_fuente.py",
        "copia_resource": "Mopy/recurso.dat",
        "adapter": "adapter/ll315/build.py",
        "python_extra": "Mopy/bash/intruso.py",
    }[alteracion]
    (run / path).write_bytes(b"drift")
    _resultado(manifest)
    with pytest.raises((ValueError, OSError)):
        verify_wrye_result(launch, manifest)


@pytest.mark.parametrize(
    "texto", ["C:/lab/../run", "C:/lab/run.", "C:/lab/run ", "C:/lab/run:ads", "//servidor/lab/run", "relativo/run"]
)
def test_payload_preserva_y_rechaza_sintaxis_peligrosa_antes_de_resolve(texto):
    with pytest.raises(ValueError):
        validate_wrye_payload({"run_root": texto, "request_sha256": "a" * 64, "expected_plugins": ["Skyrim.esm"]})


@pytest.mark.parametrize("extra", ["argv", "executable", "shell", "desconocido"])
def test_handler_nunca_spawnea_payload_con_capacidades_extra(laboratorio, monkeypatch, extra):
    manifest, _, _, _ = laboratorio
    manifest = replace(manifest, job=replace(manifest.job, payload={**manifest.job.payload, extra: "intruso"}))

    async def runner(spec, *, event_sink):
        pytest.fail("un payload rechazado nunca debe llegar al spawn")

    monkeypatch.setattr(handler, "run_brokered_process", runner)

    async def ejecutar():
        result = await handler.wrye_bash_session_handler(manifest, object())
        assert not result.success and result.exit_code is None

    asyncio.run(ejecutar())


async def test_handler_exit_no_cero_rechaza_resultado_que_declara_exito(laboratorio, monkeypatch):
    manifest, _, _, _ = laboratorio

    async def runner(spec, *, event_sink):
        _resultado(manifest)
        return VfsProcessOutcome(3, "diagnostico", "error", 0.1, True, True)

    monkeypatch.setattr(handler, "run_brokered_process", runner)
    result = await handler.wrye_bash_session_handler(manifest, object())
    assert not result.success and result.exit_code == 3
    assert result.stdout == "diagnostico"
    assert result.tool_result["stdout_truncated"] is True


def _rellenar_json(path: pathlib.Path, size: int) -> None:
    contenido = path.read_bytes()
    assert len(contenido) < size
    path.write_bytes(contenido + b" " * (size - len(contenido)))


def test_catalogo_valido_mayor_a_64kib_admite_preflight_y_postflight(laboratorio):
    manifest, pin, _, _ = laboratorio
    _rellenar_json(pin, 96 * 1024)
    launch = validate_wrye_launch(manifest)
    _resultado(manifest)
    assert verify_wrye_result(launch, manifest)["semantic_comparison"] == "PASS"


@pytest.mark.parametrize("size", [1024 * 1024, 1024 * 1024 + 1])
def test_catalogo_rechaza_el_limite_propio_de_un_mib(laboratorio, size):
    manifest, pin, _, _ = laboratorio
    _rellenar_json(pin, size)
    with pytest.raises(ValueError, match="límite"):
        validate_wrye_launch(manifest)


@pytest.mark.parametrize("name", ["bridge-request.json", "manifest.json"])
def test_request_y_config_conservan_limite_de_64kib(laboratorio, name):
    manifest, _, run, _ = laboratorio
    path = run / name
    _rellenar_json(path, 65536)
    if name == "manifest.json":
        request_path = run / "bridge-request.json"
        request = json.loads(request_path.read_text())
        request["manifest_sha256"] = _sha(path)
        _json(request_path, request)
    manifest = replace(
        manifest,
        job=replace(
            manifest.job, payload={**manifest.job.payload, "request_sha256": _sha(run / "bridge-request.json")}
        ),
    )
    with pytest.raises(ValueError, match="límite"):
        validate_wrye_launch(manifest)


@pytest.mark.parametrize("name", ["result.json", "audit.json", "imports.json"])
def test_evidencia_conserva_limite_de_64kib(laboratorio, name):
    manifest, _, run, _ = laboratorio
    launch = validate_wrye_launch(manifest)
    _resultado(manifest)
    _rellenar_json(run / name, 65536)
    with pytest.raises(ValueError, match="límite"):
        verify_wrye_result(launch, manifest)


async def test_handler_rechaza_mutacion_del_ini_efectivo_durante_build(laboratorio, monkeypatch):
    manifest, _, run, _ = laboratorio

    async def runner(spec, *, event_sink):
        (run / "Mopy/bash.ini").write_text("[General]\nsBashModData=otra_ruta\n", encoding="utf-8")
        _resultado(manifest)
        return VfsProcessOutcome(0, "", "", 0.1)

    monkeypatch.setattr(handler, "run_brokered_process", runner)
    result = await handler.wrye_bash_session_handler(manifest, object())
    assert not result.success
    assert "drift" in result.message


def test_ini_efectivo_es_obligatorio_antes_del_spawn(laboratorio):
    manifest, _, run, _ = laboratorio
    (run / "Mopy/bash.ini").unlink()
    with pytest.raises((ValueError, OSError)):
        validate_wrye_launch(manifest)


def test_targets_incluyen_proveedores_fisicos_de_plugins_virtuales(laboratorio):
    manifest, _, run, _ = laboratorio
    manifest = replace(manifest, job=replace(manifest.job, mutation_targets=manifest.job.mutation_targets))
    assert manifest.mods_dir in manifest.job.mutation_targets
    assert validate_wrye_launch(manifest).run_root == run


@pytest.mark.parametrize("omitido", range(5))
def test_omitir_un_recurso_del_censo_completo_aborta_antes_de_spawn(laboratorio, omitido):
    manifest, _, _, _ = laboratorio
    targets = manifest.job.mutation_targets
    manifest = replace(manifest, job=replace(manifest.job, mutation_targets=targets[:omitido] + targets[omitido + 1 :]))
    with pytest.raises(ValueError, match="mutation_targets"):
        validate_wrye_launch(manifest)


def test_scope_rc4_de_tres_targets_ya_no_autoriza_wb315(laboratorio):
    manifest, _, _, _ = laboratorio
    manifest = replace(manifest, job=replace(manifest.job, mutation_targets=manifest.job.mutation_targets[:3]))
    with pytest.raises(ValueError, match="mutation_targets"):
        validate_wrye_launch(manifest)


@pytest.mark.parametrize("ruta_falsa", [False, True])
def test_resolucion_usvfs_del_patch_conserva_identidad_de_ruta_virtual(laboratorio, monkeypatch, ruta_falsa):
    manifest, _, run, _ = laboratorio
    launch = validate_wrye_launch(manifest)
    _resultado(manifest)
    virtual = run / "game/Data/Bashed Patch, 0.esp"
    physical = manifest.data_root / "overwrite/Bashed Patch, 0.esp"
    original = pathlib.Path.resolve

    def resolve(path, *args, **kwargs):
        if path == virtual:
            # En POSIX se simula el destino físico; el alias DOS es de Windows.
            return pathlib.Path("\\\\?\\" + str(physical)) if physical.drive else physical
        return original(path, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "resolve", resolve)
    if ruta_falsa:
        result = json.loads((run / "result.json").read_text())
        result["artifact"]["virtual_path"] = str(physical)
        _json(run / "result.json", result)
        with pytest.raises(ValueError, match="artifact"):
            verify_wrye_result(launch, manifest)
    else:
        assert verify_wrye_result(launch, manifest)["semantic_comparison"] == "PASS"


def test_audit_embebido_no_confunde_booleano_con_entero(laboratorio):
    manifest, _, run, _ = laboratorio
    launch = validate_wrye_launch(manifest)
    result = _resultado(manifest)
    _json(run / "audit.json", {**result["audit"], "events_count": 1})
    result["audit"]["events_count"] = True
    _json(run / "result.json", result)
    with pytest.raises(ValueError, match="audit"):
        verify_wrye_result(launch, manifest)
