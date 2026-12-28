"""Admisión experimental WB315 y verificación independiente del resultado.

El catálogo es opt-in de laboratorio. Los hashes detectan drift, no un atacante
con acceso a la misma cuenta; el audit Python tampoco constituye un sandbox SO.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
import stat
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import WB315_PIN_NAME
from sky_claw.local.mo2.vfs_contracts import JsonValue
from sky_claw.local.mo2.vfs_manifest import VfsWorkerManifest
from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins, leer_estructura
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as PATCH_NAME

SIDECAR_VERSION = "wb315-ll-usvfs/1"
MERGER_SHA256 = "9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a"
_LIMIT = 65536
# El inventario del bundle real excede 64KiB; sólo el catálogo usa esta cota.
_CATALOG_LIMIT = 1024 * 1024
_PIN_KEYS = {
    "schema",
    "laboratory",
    "sidecar_version",
    "lab_root",
    "bundle_root",
    "inventory",
    "runs_root",
    "profile",
    "baseline_path",
    "baseline_sha256",
}
_REQUEST_KEYS = {
    "schema",
    "run_id",
    "profile",
    "profile_fingerprint",
    "manifest_sha256",
    "load_order",
    "inputs_sha256",
    "output_root",
}
_CONFIG_KEYS = {"schema", "game_path", "personal_path", "local_appdata_path", "patch_name", "patchers"}
_RESULT_KEYS = {
    "schema",
    "sidecar_version",
    "success",
    "message",
    "engine",
    "run_id",
    "profile",
    "profile_fingerprint",
    "request_sha256",
    "merger_sha256",
    "patchers",
    "config",
    "load_order",
    "inputs_sha256",
    "artifact",
    "audit",
    "imports_path",
}
_METADATA = ("result.json", "audit.json", "imports.json")


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _sha(value: object) -> str:
    _require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None, "sha256 inválido")
    return cast(str, value)


def _component(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 240
        and value not in {".", ".."}
        and not value.endswith((".", " "))
        and re.search(r'[<>:"/\\|?*\x00-\x1f]', value) is None
        and value.split(".")[0].upper()
        not in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    )


def _plugins(value: object) -> list[str]:
    _require(isinstance(value, list) and bool(value), "expected_plugins vacío o inválido")
    names = cast(list[object], value)
    _require(
        all(
            _component(n)
            and pathlib.Path(cast(str, n)).suffix.lower() in {".esm", ".esp", ".esl"}
            and cast(str, n).lower() != PATCH_NAME.lower()
            for n in names
        ),
        "nombre de plugin inválido",
    )
    result = cast(list[str], names)
    _require(len({n.lower() for n in result}) == len(result), "plugins duplicados")
    return result


def _path(value: object) -> pathlib.Path:
    _require(isinstance(value, (str, pathlib.Path)), "ruta inválida")
    text = str(value)
    _require(bool(text) and not text.startswith(("\\\\", "//")), "ruta de dispositivo o red no admitida")
    _require(not any(p in {".", ".."} or p.endswith((".", " ")) for p in re.split(r"[/\\]", text) if p), "ruta ambigua")
    path = pathlib.Path(text)
    _require(path.is_absolute() and ":" not in text[len(path.drive) :], "ruta debe ser absoluta sin ADS")
    # lstat ANTES de resolve: resolve borraría evidencia de symlinks/junctions.
    for current in (path, *path.parents):
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        _require(
            not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400),
            "reparse point no permitido",
        )
        _require(not stat.S_ISREG(info.st_mode) or info.st_nlink <= 1, "hardlink no permitido")
    resolved = path.resolve()
    # USVFS entrega \\?\C:\... al resolver un archivo del overlay. Esa forma
    # DOS local identifica el mismo archivo; UNC y otros namespaces no se recortan.
    if re.match(r"^\\\\\?\\[A-Za-z]:\\", str(resolved)):
        resolved = pathlib.Path(str(resolved)[4:])
    return resolved


def _inside(path: pathlib.Path, root: pathlib.Path) -> None:
    _require(path == root or root in path.parents, "ruta fuera de lab_root")


def stage6_sqlite_path(path: pathlib.Path) -> pathlib.Path:
    """Valida el destino físico y los sidecars que SQLite puede abrir."""
    database = _path(path)
    for suffix in ("-wal", "-shm", "-journal"):
        _path(path.with_name(path.name + suffix))
    return database


def stage6_coordination_databases(controller: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """Ubicación D-01 para el HOME privado que admite Stage 6."""
    from sky_claw.app.db.load_order_coordination import rutas_autoridad_load_order

    coordination = controller / "home/.sky_claw/state/locks"
    # Examinar los componentes originales antes de resolver las rutas de la autoridad.
    order_db, marker = rutas_autoridad_load_order(coordination.parent)
    stage6_sqlite_path(order_db)
    _path(marker)
    return stage6_sqlite_path(coordination / "locks.db"), stage6_sqlite_path(coordination / "journal.db")


def wrye_mutation_targets(run: pathlib.Path, data: pathlib.Path, profile: str) -> tuple[pathlib.Path, ...]:
    """Censo WB específico: corrida, proveedores, perfil seleccionado e INI MO2."""
    _require(_component(profile), "perfil inválido")
    return tuple(
        _path(p)
        for p in (run, data / "overwrite", data / "mods", data / "profiles" / profile, data / "ModOrganizer.ini")
    )


def _digest(path: pathlib.Path) -> str:
    path = _path(path)
    _require(path.is_file(), f"archivo requerido: {path.name}")
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        _require(key not in result, "clave JSON duplicada")
        result[key] = value
    return result


def _json(path: pathlib.Path, *, limit: int = _LIMIT) -> object:
    path = _path(path)
    with path.open("rb") as stream:
        data = stream.read(limit)
    _require(len(data) < limit, f"JSON excede límite de {limit} bytes")
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique)


def _object(value: object, keys: set[str], label: str) -> dict[str, object]:
    _require(isinstance(value, dict) and set(value) == keys, f"campos inválidos de {label}")
    return cast(dict[str, object], value)


def _schema(value: Mapping[str, object]) -> None:
    _require(type(value["schema"]) is int and value["schema"] == 1, "schema incompatible")


def validate_wrye_payload(payload: Mapping[str, object]) -> None:
    """El IPC no transporta capacidad para elegir ejecutables ni argumentos."""
    _object(dict(payload), {"run_root", "request_sha256", "expected_plugins"}, "payload")
    _path(payload["run_root"])
    _sha(payload["request_sha256"])
    _plugins(payload["expected_plugins"])


def _inventory(bundle: pathlib.Path, *, allow_empty: bool = False) -> dict[str, str]:
    _require(bundle.is_dir(), "bundle ausente")
    inventory: dict[str, str] = {}
    pending = [bundle]
    while pending:
        folder = pending.pop()
        for entry in folder.iterdir():
            checked = _path(entry)
            if checked.is_dir():
                _require(allow_empty or any(checked.iterdir()), "directorio vacío fuera del inventario")
                pending.append(checked)
            else:
                _require(checked.is_file(), "entrada especial en bundle")
                inventory[checked.relative_to(bundle).as_posix()] = _digest(checked)
    return inventory


def _effective_sources(run: pathlib.Path, inventory: Mapping[str, object]) -> None:
    """Toda copia de fuente/recurso usada por el hijo conserva el pin del bundle.

    bash.ini es privado de la corrida. Logs/settings nuevos pueden aparecer;
    código adicional nunca puede colarse como un módulo importable.
    """
    for prefix, target in (("sources/Mopy/", run / "Mopy"), ("sources/ll315/", run / "adapter/ll315")):
        expected = {
            key.removeprefix(prefix): value
            for key, value in inventory.items()
            if key.startswith(prefix) and key.removeprefix(prefix) != "bash.ini"
        }
        _require(bool(expected), "faltan fuentes en el bundle")
        actual = _inventory(_path(target), allow_empty=True)
        _require(
            all(actual.get(key) == value for key, value in expected.items()), "drift de fuentes/recursos efectivos"
        )
        for extra in set(actual) - set(expected) - {"bash.ini"}:
            _require(
                pathlib.PurePosixPath(extra).suffix.lower() not in {".py", ".pyc", ".pyo", ".pyd", ".dll", ".exe"},
                "código extra fuera del pin",
            )


@dataclass(frozen=True, slots=True)
class WryeBashLaunch:
    executable: pathlib.Path
    arguments: tuple[str, ...]
    cwd: pathlib.Path
    run_root: pathlib.Path
    output_root: pathlib.Path
    request_hash: str
    catalog: pathlib.Path
    catalog_hash: str
    baseline_path: pathlib.Path
    baseline_hash: str
    config_hash: str
    request: dict[str, object]
    effective_config: dict[str, object]
    bash_ini_sha256: str


def _validate(manifest: VfsWorkerManifest, *, before: bool) -> WryeBashLaunch:
    validate_wrye_payload(manifest.job.payload)
    _require(manifest.job.tool_id == "wrye_bash", "tool_id incorrecto")
    install = _path(manifest.install_root)
    data = _path(manifest.data_root)
    _require(data == install and _path(manifest.mods_dir) == data / "mods", "sólo instancia portátil experimental")
    catalog_path = _path(install / "plugins/skyclaw_bridge" / WB315_PIN_NAME)
    catalog = _object(_json(catalog_path, limit=_CATALOG_LIMIT), _PIN_KEYS, "catálogo")
    _schema(catalog)
    _require(
        catalog["laboratory"] is True and catalog["sidecar_version"] == SIDECAR_VERSION,
        "pin no experimental o versión incompatible",
    )
    lab = _path(catalog["lab_root"])
    _require(lab.is_dir(), "lab_root ausente")
    bundle = _path(catalog["bundle_root"])
    runs = _path(catalog["runs_root"])
    baseline = _path(catalog["baseline_path"])
    output = _path(data / "overwrite")
    run = _path(manifest.job.payload["run_root"])
    for path in (install, data, _path(manifest.mods_dir), catalog_path, bundle, runs, baseline, output, run):
        _inside(path, lab)
    _require(bundle != catalog_path and bundle not in catalog_path.parents, "catálogo dentro del bundle")
    _require(
        run.parent == runs and run.name == manifest.job.job_id and str(uuid.UUID(run.name)) == run.name,
        "run_root no coincide con el job UUID",
    )
    _require(run.is_dir() and output.is_dir(), "run y overwrite deben existir")
    _require(run != output and run not in output.parents and output not in run.parents, "targets solapados")
    _require(_path(manifest.virtual_data_dir) == run / "game/Data", "Data virtual no coincide")
    _require(catalog["profile"] == manifest.job.profile and _component(catalog["profile"]), "perfil fuera del pin")
    targets = tuple(_path(p) for p in manifest.job.mutation_targets)
    # USVFS puede dirigir una escritura virtual al proveedor físico en mods.
    # RC5 incluye además el estado de MO2 que el censo nativo vio normalizar.
    _require(
        len(targets) == 5 and set(targets) == set(wrye_mutation_targets(run, data, manifest.job.profile)),
        "mutation_targets incompletos o adicionales",
    )
    _require(
        all(
            a != b and a not in b.parents and b not in a.parents
            for i, a in enumerate(targets)
            for b in targets[i + 1 :]
        ),
        "targets solapados",
    )
    inventory = catalog["inventory"]
    _require(isinstance(inventory, dict) and bool(inventory), "inventory inválido")
    for relative, expected in cast(dict[str, object], inventory).items():
        _require(
            isinstance(relative, str)
            and "\\" not in relative
            and not relative.startswith("/")
            and all(_component(p) for p in relative.split("/")),
            "ruta inválida en inventory",
        )
        _sha(expected)
    _require(_inventory(bundle) == inventory, "drift de bundle/inventory")
    _effective_sources(run, cast(dict[str, object], inventory))
    _require(_digest(run / "Mopy/bash/patcher/patchers/mergers.py") == MERGER_SHA256, "drift de merger efectivo")
    executable = _path(bundle / "SkyClawWB315LL.exe")
    _require("SkyClawWB315LL.exe" in cast(dict[str, object], inventory), "ejecutable fuera del pin")
    baseline_hash = _sha(catalog["baseline_sha256"])
    _require(_digest(baseline) == baseline_hash, "drift de baseline")
    reference = leer_estructura(baseline)
    _require(any(sig in {"LVLI", "LVLN", "LVSP"} for sig, _ in reference.registros), "baseline sin leveled lists")
    if before:
        for name in (*_METADATA, "game/Data/" + PATCH_NAME):
            path = _path(run / name)
            _require(not path.exists(), "evidencia o parche previo")
        _require(not _path(output / PATCH_NAME).exists(), "parche físico previo")
    request_path = run / "bridge-request.json"
    request_hash = _digest(request_path)
    _require(request_hash == manifest.job.payload["request_sha256"], "drift de request")
    request = _object(_json(request_path), _REQUEST_KEYS, "request")
    _schema(request)
    _require(
        request["run_id"] == manifest.job.job_id
        and request["profile"] == manifest.job.profile
        and request["profile_fingerprint"] == manifest.job.expected_fingerprint,
        "request apunta a otra sesión",
    )
    _sha(request["profile_fingerprint"])
    expected_plugins = _plugins(manifest.job.payload["expected_plugins"])
    _require(request["load_order"] == expected_plugins, "load_order incompleto")
    _require(_path(request["output_root"]) == output, "output_root debe ser overwrite")
    inputs = request["inputs_sha256"]
    _require(isinstance(inputs, dict) and set(inputs) == set(expected_plugins), "inventario de inputs incompleto")
    for name in expected_plugins:
        _require(_digest(run / "game/Data" / name) == _sha(cast(dict[str, object], inputs)[name]), "drift de input")
    config_path = run / "manifest.json"
    config_hash = _digest(config_path)
    _require(config_hash == _sha(request["manifest_sha256"]), "drift de config")
    config = _object(_json(config_path), _CONFIG_KEYS, "manifest ll315")
    _schema(config)
    for key, suffix in (("game_path", "game"), ("personal_path", "personal"), ("local_appdata_path", "local")):
        _require(_path(config[key]) == run / suffix, "paths de config incorrectos")
    _require(config["patch_name"] == PATCH_NAME, "patch_name incorrecto")
    patchers = _object(config["patchers"], {"Leveled Lists"}, "patchers")
    lists = _object(patchers["Leveled Lists"], {"enabled", "sources"}, "Leveled Lists")
    _require(
        lists["enabled"] is True and isinstance(lists["sources"], list) and bool(lists["sources"]), "sources inválido"
    )
    sources: dict[str, object] = {}
    for raw in cast(list[object], lists["sources"]):
        source = _object(raw, {"plugin", "tags"}, "source")
        source_name = source["plugin"]
        tags = source["tags"]
        _require(
            isinstance(source_name, str)
            and source_name in expected_plugins
            and source_name.lower() not in {n.lower() for n in sources},
            "source ausente o duplicada",
        )
        _require(
            isinstance(tags, list) and all(isinstance(t, str) and t in {"Relev", "Delev"} for t in tags),
            "tags inválidos",
        )
        _require(len(cast(list[str], tags)) == len(set(cast(list[str], tags))), "tags duplicados")
        sources[cast(str, source_name)] = sorted(cast(list[str], tags))
    effective: dict[str, object] = {"ListsMerger": {"sources": sources, "remove_empty_sublists": False}}
    return WryeBashLaunch(
        executable,
        ("--run-root", str(run)),
        run,
        run,
        output,
        request_hash,
        catalog_path,
        _digest(catalog_path),
        baseline,
        baseline_hash,
        config_hash,
        request,
        effective,
        _digest(run / "Mopy/bash.ini"),
    )


def validate_wrye_launch(manifest: VfsWorkerManifest) -> WryeBashLaunch:
    """Valida el pin completo y la receta antes del único spawn autorizado."""
    return _validate(manifest, before=True)


def same_json(left: object, right: object) -> bool:
    """Distingue contadores enteros, flotantes y booleanos, incluso en objetos anidados."""
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def read_wrye_physical_result(run: pathlib.Path, output_root: pathlib.Path) -> tuple[dict[str, object], pathlib.Path]:
    """Valida la salida en disco desde el worker y al releerla sin el overlay de MO2."""
    return _leer_resultado(run, output_root, snapshot=False)


def read_wrye_snapshot_result(run: pathlib.Path) -> tuple[dict[str, object], pathlib.Path]:
    """Admite el formato del motor de copia sólo en su directorio privado."""
    return _leer_resultado(run, run / "out", snapshot=True)


def read_wrye_readonly_result(run: pathlib.Path) -> tuple[dict[str, object], pathlib.Path]:
    """Contrato exclusivo de la edición para lectura en sitio."""
    result, physical = _leer_resultado(run, run / "out", snapshot=True, lectura=True)
    _require(result["sidecar_version"] == "wb315-ll-read/1", "versión externa no compatible")
    _sha(result["view_sha256"])
    return result, physical


def _leer_resultado(
    run: pathlib.Path, output_root: pathlib.Path, *, snapshot: bool, lectura: bool = False
) -> tuple[dict[str, object], pathlib.Path]:
    keys = _RESULT_KEYS | {"resources"} if snapshot else _RESULT_KEYS
    if lectura:
        _require(snapshot, "la vista externa requiere un directorio privado")
        keys = keys | {"view_sha256"}
    result = _object(_json(run / "result.json"), keys, "result")
    _schema(result)
    _require(result["success"] is True and result["message"] == "", "sidecar no reporta éxito canónico")
    audit = _object(_json(run / "audit.json"), {"path", "events_count", "violations"}, "audit")
    _require(
        audit["path"] == str(run / "audit.json")
        and type(audit["events_count"]) is int
        and audit["events_count"] > 0
        and audit["violations"] == []
        and same_json(result["audit"], audit),
        "audit inválido o con violaciones",
    )
    _require(result["imports_path"] == str(run / "imports.json"), "imports_path incorrecto")
    imports = _json(run / "imports.json")
    _require(
        isinstance(imports, list) and bool(imports) and all(isinstance(n, str) and bool(n) for n in imports),
        "imports inválido",
    )
    for module in cast(list[str], imports):
        _require(
            module.split(".")[0] not in {"wx", "tkinter"}
            and not any(
                module == prefix or module.startswith(prefix + ".")
                for prefix in ("bash.basher", "bash.balt", "bash.gui")
            ),
            "import GUI prohibido",
        )
    prefix = "snapshot_path" if snapshot else "virtual_path"
    artifact = _object(result["artifact"], {prefix, "physical_path", "size", "sha256"}, "artifact")
    virtual_path = run / "game/Data" / PATCH_NAME
    physical_path = output_root / PATCH_NAME
    _require(
        artifact[prefix] == str(virtual_path) and artifact["physical_path"] == str(physical_path),
        "artifact fuera del destino",
    )
    physical = _path(physical_path)
    _require(
        type(artifact["size"]) is int and artifact["size"] > 0 and physical.stat().st_size == artifact["size"],
        "artifact vacío o tamaño divergente",
    )
    _require(_digest(physical) == _sha(artifact["sha256"]), "hash artifact divergente")
    return result, physical


def verify_wrye_result(launch: WryeBashLaunch, manifest: VfsWorkerManifest) -> dict[str, JsonValue]:
    """Revalida todas las entradas y exige paridad semántica independiente."""
    current = _validate(manifest, before=False)
    _require(current == launch, "drift de lanzamiento durante build")
    run = launch.run_root
    result, physical = read_wrye_physical_result(run, launch.output_root)
    expected = {
        "sidecar_version": SIDECAR_VERSION,
        "engine": "v315",
        "run_id": manifest.job.job_id,
        "profile": manifest.job.profile,
        "profile_fingerprint": manifest.job.expected_fingerprint,
        "request_sha256": launch.request_hash,
        "merger_sha256": MERGER_SHA256,
        "patchers": ["LeveledListsPatcher"],
        "config": launch.effective_config,
        "load_order": launch.request["load_order"],
        "inputs_sha256": launch.request["inputs_sha256"],
    }
    _require(
        all(
            json.dumps(result[key], sort_keys=True) == json.dumps(value, sort_keys=True)
            for key, value in expected.items()
        ),
        "resultado/config/identidad incoherentes",
    )
    virtual = _path(run / "game/Data" / PATCH_NAME)
    artifact = cast(dict[str, object], result["artifact"])
    _require(
        virtual.stat().st_size == physical.stat().st_size == artifact["size"], "artifact vacío o tamaño divergente"
    )
    _require(_digest(virtual) == _digest(physical) == _sha(artifact["sha256"]), "hash artifact divergente")
    comparison = comparar_plugins(leer_estructura(launch.baseline_path), leer_estructura(physical))
    _require(comparison.equivalentes, "comparación semántica FAIL: " + "; ".join(comparison.diferencias))
    return {
        "success": True,
        "message": "",
        "sidecar": cast(dict[str, JsonValue], result),
        "semantic_comparison": "PASS",
    }
