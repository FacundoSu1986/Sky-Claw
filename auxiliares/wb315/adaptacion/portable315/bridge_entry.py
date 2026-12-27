"""Hijo LL ONLY para copias dedicadas de Sky-Claw (G58). Identificación actualizada el 24-12-2026. SPDX-License-Identifier: GPL-3.0-or-later.

Las guardas Python son defensa del experimento, no un sandbox nativo del SO.
El controlador entrega una copia física y controla la ejecución completa.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.abc
import json
import os
import re
import struct
import sys
import tempfile
import uuid
from pathlib import Path

from ll315.config import validar_manifest
from ll315.safety import regular
from portable315.layout import comprobar, pareja

MERGER_SHA256 = "9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a"
PATCH = "Bashed Patch, 0.esp"
VERSION = "wb315-ll-profile/1"
LIMIT = 65536
REQUEST_KEYS = {
    "schema",
    "run_id",
    "profile",
    "profile_fingerprint",
    "manifest_sha256",
    "load_order",
    "inputs_sha256",
    "output_root",
}
METADATA = ("result.json", "audit.json", "imports.json")


def digest(path):
    regular(path)
    if not path.is_file():
        raise ValueError("archivo regular requerido")
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def read_json(path):
    regular(path)
    if path.stat().st_size >= LIMIT:
        raise ValueError("JSON excede el límite")

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("clave JSON duplicada")
            value[key] = item
        return value

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def component(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 240
        and value not in {".", ".."}
        and not value.endswith((".", " "))
        and not re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
        and value.split(".")[0].upper()
        not in {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
        }
    )


def hex_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def validate_request(request, root):
    if not isinstance(request, dict) or set(request) != REQUEST_KEYS:
        raise ValueError("request no reconocido")
    if type(request["schema"]) is not int or request["schema"] != 1:
        raise ValueError("schema inválido")
    if (
        not isinstance(request["run_id"], str)
        or str(uuid.UUID(request["run_id"])) != request["run_id"]
    ):
        raise ValueError("run_id inválido")
    if not component(request["profile"]):
        raise ValueError("perfil inválido")
    if not all(
        hex_sha(request[key]) for key in ("profile_fingerprint", "manifest_sha256")
    ):
        raise ValueError("hash inválido")
    order = request["load_order"]
    if (
        not isinstance(order, list)
        or not order
        or any(
            not component(name)
            or Path(name).suffix.lower() not in {".esm", ".esp", ".esl"}
            or name.lower() == PATCH.lower()
            for name in order
        )
        or len({name.lower() for name in order}) != len(order)
    ):
        raise ValueError("load_order inválido")
    hashes = request["inputs_sha256"]
    if (
        not isinstance(hashes, dict)
        or set(hashes) != set(order)
        or not all(hex_sha(value) for value in hashes.values())
    ):
        raise ValueError("inventario de inputs inválido")
    if not isinstance(request["output_root"], str):
        raise TypeError("output_root inválido")
    output = comprobar(Path(request["output_root"]), "overwrite")
    pareja(root, output, request["run_id"], request["profile"])
    selection = root / "profile.json"
    regular(selection)
    if (
        not selection.is_file()
        or selection.stat().st_nlink != 1
        or read_json(selection) != {
            key: request[key] for key in ("run_id", "profile", "profile_fingerprint")
        }
    ):
        raise ValueError("la solicitud no coincide con la selección de MO2")
    if root.is_relative_to(output) or output == root or not output.is_dir():
        raise ValueError(
            "output_root debe ser el directorio de salida privado, existente y no ancestro de R"
        )
    return output


def verify_inputs(root, request):
    actual = {name: digest(root / "game/Data" / name) for name in request["load_order"]}
    if actual != request["inputs_sha256"]:
        raise ValueError("drift de inputs_sha256")
    return actual


def graphical(name):
    return name.split(".")[0] in {"wx", "tkinter"} or any(
        name == prefix or name.startswith(prefix + ".")
        for prefix in ("bash.basher", "bash.balt", "bash.gui")
    )


class Guard(importlib.abc.MetaPathFinder):
    """Enumera las mutaciones Python relevantes; no intercepta llamadas nativas."""

    SINGLE = frozenset(
        {
            "os.remove",
            "os.rmdir",
            "os.mkdir",
            "os.utime",
            "os.chmod",
            "os.chown",
            "os.truncate",
            "os.setxattr",
            "os.removexattr",
        }
    )
    DOUBLE = frozenset({"os.rename", "os.link", "os.symlink"})
    PROCESS = frozenset(
        {
            "subprocess.Popen",
            "os.system",
            "os.startfile",
            "os.startfile/2",
            "os.exec",
            "os.posix_spawn",
            "os.spawn",
            "pty.spawn",
        }
    )

    def __init__(self, root, output):
        self.roots = (root, output)
        self.events_count = 0
        self.violations = []
        self.active = True

    def reject(self, event):
        if len(self.violations) < 32:
            self.violations.append(event)
        raise PermissionError(f"operación no autorizada: {event}")

    def find_spec(self, fullname, path=None, target=None):
        if self.active and graphical(fullname):
            self.reject("import " + fullname)

    def __call__(self, event, args):
        if not self.active:
            return
        if event in self.PROCESS:
            self.events_count += 1
            self.reject(event)
        targets = ()
        if (
            event == "open"
            and isinstance(args[2], int)
            and args[2]
            & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
        ):
            targets = args[:1]
        elif event in self.SINGLE:
            targets = args[:1]
            if (
                event
                in {
                    "os.remove",
                    "os.rmdir",
                    "os.mkdir",
                    "os.chmod",
                    "os.chown",
                    "os.utime",
                }
                and isinstance(args[-1], int)
                and args[-1] != -1
            ):
                self.reject(event + " dir_fd")
        elif event in self.DOUBLE:
            targets = args[:2]
            if event in {"os.rename", "os.link"} and any(
                value != -1 for value in args[2:]
            ):
                self.reject(event + " dir_fd")
            if event == "os.symlink":
                self.reject(event)
        for target in targets:
            self.events_count += 1
            if not isinstance(target, (str, bytes, os.PathLike)):
                self.reject(event + " descriptor")
            try:
                path = Path(os.fsdecode(target)).absolute()
                regular(path)
                resolved = path.resolve()
                # USVFS devuelve aliases extendidos de archivos redirigidos.
                # Sólo normalizar la forma DOS local; otros namespaces siguen fuera.
                if re.match(r"^\\\\\?\\[A-Za-z]:\\", str(resolved)):
                    resolved = Path(str(resolved)[4:])
                regular(resolved)
                if not any(resolved.is_relative_to(root) for root in self.roots):
                    self.reject(
                        event
                        + " fuera de scope: "
                        + str(path)
                        + " -> "
                        + str(resolved)
                        + " roots="
                        + repr(self.roots)
                    )
            except ValueError:
                self.reject(event + " reparse")


def private_environment(root):
    mapping = {
        "HOME": "home",
        "USERPROFILE": "home",
        "APPDATA": "roaming",
        "LOCALAPPDATA": "local",
        "TEMP": "temp",
        "TMP": "temp",
        "XDG_CONFIG_HOME": "roaming",
    }
    previous = {key: os.environ.get(key) for key in mapping}
    for key, folder in mapping.items():
        target = root / folder
        regular(target)
        target.mkdir(exist_ok=True)
        os.environ[key] = str(target)
    return previous


def artifact(root, output, built):
    virtual = root / "game/Data" / PATCH
    physical = output / PATCH
    virtual_sha = digest(virtual)
    with virtual.open("rb") as stream:
        header = stream.read(24)
    if (
        len(header) < 24
        or header[:4] != b"TES4"
        or struct.unpack_from("<I", header, 4)[0] == 0
        or 24 + struct.unpack_from("<I", header, 4)[0] > virtual.stat().st_size
    ):
        raise ValueError("ESP vacío o header TES4 inválido")
    if virtual_sha != built.get("artifact_sha256") or output != root / "out":
        raise ValueError("salida privada distinta del artefacto")
    regular(physical)
    with virtual.open("rb") as src, physical.open("xb") as dest:
        for block in iter(lambda: src.read(1024 * 1024), b""):
            dest.write(block)
    if digest(physical) != virtual_sha or digest(virtual) != virtual_sha:
        raise ValueError("la salida cambió durante la copia")
    return {
        "snapshot_path": str(virtual),
        "physical_path": str(physical),
        "size": virtual.stat().st_size,
        "sha256": virtual_sha,
    }


def run(run_root, *, builder=None):
    """Ejecuta una corrida; builder inyectable sólo para tests sin WB ni overlay."""
    testing = builder is not None
    try:
        root = comprobar(Path(run_root), "run")
        if not root.is_dir() or any((root / name).exists() for name in METADATA):
            return 2
        for name in METADATA:
            regular(root / name)
        # Reservas exclusivas: nunca reemplazar evidencia previa.
        handles = {}
        for name in METADATA:
            handles[name] = (root / name).open("x", encoding="utf-8")
    except (OSError, ValueError):
        for handle in locals().get("handles", {}).values():
            handle.close()
        return 2
    value = {
        "schema": 1,
        "sidecar_version": VERSION,
        "success": False,
        "message": "fallo del sidecar",
        "engine": "v315",
    }
    guard = None
    previous = {}
    cwd = Path.cwd()
    old_temp = tempfile.tempdir
    old_bytecode = sys.dont_write_bytecode
    phase = "preflight"
    try:
        request = read_json(root / "bridge-request.json")
        value["request_sha256"] = digest(root / "bridge-request.json")
        if isinstance(request, dict):
            for key in ("run_id", "profile", "profile_fingerprint"):
                item = request.get(key)
                if (key == "profile_fingerprint" and hex_sha(item)) or (
                    key != "profile_fingerprint" and component(item)
                ):
                    value[key] = item
        output = validate_request(request, root)
        profile_sha = digest(root / "profile.json")
        value.update(
            {key: request[key] for key in ("run_id", "profile", "profile_fingerprint")}
        )
        manifest = read_json(root / "manifest.json")
        if digest(root / "manifest.json") != request["manifest_sha256"]:
            raise ValueError("drift del manifiesto")
        sources = validar_manifest(manifest, root)
        if not set(sources).issubset(request["load_order"]):
            raise ValueError("fuente ausente del load_order")
        merger = root / "Mopy/bash/patcher/patchers/mergers.py"
        if digest(merger) != MERGER_SHA256:
            raise ValueError("drift del merger v315")
        verify_inputs(root, request)
        if any((folder / PATCH).exists() for folder in (root / "game/Data", output)):
            raise ValueError("el parche debe ser nuevo en ambas vistas")
        guard = Guard(root, output)
        sys.addaudithook(guard)
        sys.meta_path.insert(0, guard)
        if any(graphical(name) for name in sys.modules):
            guard.reject("GUI ya importada")
        previous = private_environment(root)
        tempfile.tempdir = str(root / "temp")
        sys.dont_write_bytecode = True
        os.chdir(root)
        if builder is None:
            from portable315.build import build

            builder = build
        phase = "engine"
        built = builder(root)
        phase = "postflight"
        expected = {
            "ListsMerger": {
                "sources": {name: sorted(tags) for name, tags in sources.items()},
                "remove_empty_sublists": False,
            }
        }
        if (
            not isinstance(built, dict)
            or built.get("success") is not True
            or built.get("message") != ""
            or built.get("engine") != "v315"
            or built.get("patchers") != ["LeveledListsPatcher"]
            or json.dumps(built.get("config"), sort_keys=True)
            != json.dumps(expected, sort_keys=True)
            or built.get("load_order") != request["load_order"]
        ):
            raise ValueError("resultado/config/load_order efectivos no equivalentes")
        inputs = verify_inputs(root, request)
        if (
            digest(root / "manifest.json") != request["manifest_sha256"]
            or digest(root / "bridge-request.json") != value["request_sha256"]
            or digest(merger) != MERGER_SHA256
            or digest(root / "profile.json") != profile_sha
            or validate_request(request, root) != output
        ):
            raise ValueError("drift de request/manifiesto/merger durante build")
        final_artifact = artifact(root, output, built)
        if guard.violations:
            raise ValueError("el motor intentó una operación prohibida")
        value.update(
            success=True,
            message="",
            merger_sha256=MERGER_SHA256,
            patchers=built["patchers"],
            config=expected,
            load_order=request["load_order"],
            inputs_sha256=inputs,
            artifact=final_artifact,
            resources=built["resources"],
        )
    except Exception as exc:  # noqa: BLE001 — boundary del hijo: todo fallo del motor produce evidencia cerrada.
        # Mensaje acotado sin volcar rutas, contenido de plugins ni secretos.
        value.update(
            success=False,
            message=f"LL ONLY rechazado en {phase} ({type(exc).__name__})",
            trace=[(Path(f.filename).name, f.lineno) for f in __import__("traceback").extract_tb(exc.__traceback__)[-8:]],
        )
    finally:
        audit = {
            "path": str(root / "audit.json"),
            "events_count": guard.events_count if guard else 0,
            "violations": guard.violations if guard else [],
        }
        value.update(audit=audit, imports_path=str(root / "imports.json"))
        try:
            payload = json.dumps(value, ensure_ascii=True)
            if len(payload.encode("utf-8")) >= LIMIT:
                value = {
                    key: item
                    for key, item in value.items()
                    if key
                    not in {
                        "config",
                        "inputs_sha256",
                        "load_order",
                        "artifact",
                        "patchers",
                        "merger_sha256",
                    }
                }
                value.update(
                    success=False, message="Resultado excede el límite de 64KiB."
                )
                payload = json.dumps(value)
            handles["audit.json"].write(json.dumps(audit))
            handles["imports.json"].write(json.dumps(sorted(sys.modules)))
            handles["result.json"].write(payload)
        finally:
            for handle in handles.values():
                handle.close()
            if guard and testing:
                guard.active = False
                sys.meta_path.remove(guard)
            if testing:
                # Sólo el motor falso comparte intérprete con pytest. El hijo
                # auténtico conserva las guardas y el entorno hasta terminar.
                os.chdir(cwd)
                tempfile.tempdir = old_temp
                sys.dont_write_bytecode = old_bytecode
                for key, original in previous.items():
                    if original is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = original
    return 0 if value["success"] else 3


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="WB315 LL ONLY snapshot child", allow_abbrev=False
    )
    parser.add_argument("--run-root", required=True, type=Path)
    args = parser.parse_args(argv)
    return run(args.run_root)


if __name__ == "__main__":
    raise SystemExit(main())
