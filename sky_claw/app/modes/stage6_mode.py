"""Arranque de Stage 6 en la VM y selección explícita de lectura en una GUI aislada."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import socket
import sys
import tomllib
import uuid
from typing import TYPE_CHECKING, Any

from sky_claw.aislamiento import perfil_aislado
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2.vfs_broker import vfs_instance_id
from sky_claw.local.mo2.wb315_transaction import fenced_io
from sky_claw.local.mo2.wrye_bash_contract import _path, stage6_coordination_databases, stage6_sqlite_path
from sky_claw.rutas_db import SUFIJOS_DERIVADOS, ruta_derivada_de_db

if TYPE_CHECKING:
    from sky_claw.local.mo2.wb315_calculo_lectura import SesionLectura


def validate_stage6_entry(argv: list[str]) -> None:
    """No escribe: se ejecuta antes de Config/logging en ambas entradas."""
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for name in ("mode", "mo2-root", "profile", "skyrim-path", "db-path", "staging-dir", "install-dir"):
        parser.add_argument("--" + name)
    try:
        args, _ = parser.parse_known_args(argv)
    except SystemExit:
        # argv roto (p. ej. «--mode» sin valor): no DECLARA stage6, así que no es esta entrada la que lo rechaza; lo
        # informa el parser principal dentro del try de main(). Un SystemExit acá escaparía del manejo de errores.
        return
    if args.mode != "stage6":
        return
    if not all(getattr(args, name) for name in ("mo2_root", "skyrim_path", "db_path", "staging_dir", "install_dir")):
        raise ValueError("stage6 requiere rutas privadas explícitas de instancia, juego, DB, staging e instalación")
    if not perfil_aislado():
        raise ValueError("stage6 requiere SKYCLAW_ISOLATED activo")
    mo2 = _path(pathlib.Path(args.mo2_root))
    run_id = mo2.parent.name
    if str(uuid.UUID(run_id)) != run_id or mo2.name != "mo2" or mo2.parent.parent.name != "instances":
        raise ValueError("instancia fuera de la receta privada")
    root = mo2.parent.parent.parent
    lab.admit(
        root,
        frozen=getattr(sys, "frozen", False),
        machine=socket.gethostname(),
        executable=pathlib.Path(sys.executable),
    )
    if args.profile != "WB315RC" or _path(pathlib.Path(args.skyrim_path)) != root / "runs" / run_id / "game":
        raise ValueError("perfil o juego distintos del binding")
    controller = root / "controller"
    if _path(pathlib.Path.cwd()) != controller:
        raise ValueError("cwd debe ser la base canónica del candidato")
    paths = [pathlib.Path(args.db_path), pathlib.Path(args.staging_dir), pathlib.Path(args.install_dir)]
    for key, folder in {
        "HOME": "home",
        "USERPROFILE": "home",
        "APPDATA": "roaming",
        "LOCALAPPDATA": "local",
        "TEMP": "temp",
        "TMP": "temp",
    }.items():
        value = os.environ.get(key)
        if not value or _path(pathlib.Path(value)) != controller / folder:
            raise ValueError("entorno privado fuera de la base canónica: " + key)
    if any(not _path(p).is_relative_to(root) for p in paths):
        raise ValueError("estado de aplicación fuera de la raíz privada")
    lock_db, _ = stage6_coordination_databases(controller)
    registry = pathlib.Path(args.db_path)
    if registry.suffix != ".db":
        raise ValueError("el registro Stage6 requiere extensión .db")
    # AppContext deriva history/vault del mismo argumento; validar los tres destinos antes de SQLite.
    for candidata in (registry, *(ruta_derivada_de_db(registry, sufijo) for sufijo in SUFIJOS_DERIVADOS)):
        database = stage6_sqlite_path(candidata)
        if (
            not database.is_relative_to(root)
            or database.is_relative_to(lock_db.parent)
            or database.is_relative_to(lock_db.parent.parent / "load_order")
        ):
            raise ValueError("la DB de aplicación no puede usar el estado de coordinación Stage6")
    _path(controller / ".skyclaw_backups/snapshots")
    instance_id = vfs_instance_id(mo2)
    broker_state = controller / "home/.sky_claw/vfs_bridge" / instance_id
    for name in (
        "jobs",
        f"{instance_id}.json",
        f".{instance_id}.guard",
        f".{instance_id}.lock",
        f".{instance_id}.quarantine",
    ):
        _path(broker_state / name)
    config_path = _path(controller / "home/.sky_claw/config.toml")
    loaded = sys.modules.get("sky_claw.config")
    if loaded is not None:
        config_class = getattr(loaded, "Config", None)
        if (
            _path(getattr(config_class, "DEFAULT_CONFIG_FILE", None)) != config_path
            or _path(getattr(config_class, "DEFAULT_CONFIG_DIR", None)) != config_path.parent
        ):
            raise ValueError("Config ya importada desde otra base")
    if (controller / "sky_claw_config.json").exists():
        raise ValueError("migración legacy pendiente; no se permite durante el gate Stage6")
    if config_path.stat().st_size >= 2 * 1024 * 1024:
        raise ValueError("config demasiado grande")
    validate_stage6_config(tomllib.loads(config_path.read_text(encoding="utf-8")), config_path, args)


def _lectura_gui(config: Any, args: argparse.Namespace) -> SesionLectura:
    """Las dos carpetas sólo configuran esta GUI. El servicio conserva la aprobación y el guard de LOOT."""
    from sky_claw.local.mo2.wb315_calculo_lectura import SesionLectura
    from sky_claw.local.tools.wrye_bash_service import Stage6Mode, _stage6_options

    if args.mode != "gui" or not perfil_aislado() or args.stage6_audit_case != "build":
        raise ValueError("La lectura de WB315 requiere una sesión gráfica aislada sin variantes de auditoría.")
    datos = getattr(config, "_data", config)
    opciones = _stage6_options(datos.get("stage6"))
    if (
        opciones.mode is not Stage6Mode.HEADLESS_EXPERIMENTAL
        or args.profile != opciones.profile
        or datos.get("loot_local_only") is not True
    ):
        raise ValueError("Elegí el perfil autorizado para WB315 y las listas locales de LOOT.")
    aux, destino = map(_path, args.wb315_lectura)
    for clave in ("mo2_root", "skyrim_path", "install_dir", "loot_exe"):
        if _path(datos.get(clave)) != _path(getattr(args, clave)):
            raise ValueError("La configuración cambia las rutas de la sesión de WB315.")
    mo, juego, loot = _path(args.mo2_root), _path(args.skyrim_path), _path(args.loot_exe)
    if (
        not _path(mo / "portable.txt").is_file()
        or not _path(juego / "Data").is_dir()
        or not loot.is_file()
        or loot.name.lower() != "loot.exe"
        or not _path(aux / "SkyClawWB315LL.exe").is_file()
    ):
        raise ValueError("Falta la instancia portable, el juego, LOOT o el auxiliar de WB315.")
    directorios = (mo, juego, aux, destino)
    for i, ruta in enumerate(directorios):
        if not ruta.is_dir() or any(ruta.is_relative_to(otra) or otra.is_relative_to(ruta) for otra in directorios[:i]):
            raise ValueError("Separá el organizador, el auxiliar, el juego y el destino privado.")
    if destino.is_relative_to(loot.parent) or loot.is_relative_to(destino):
        raise ValueError("Las salidas y LOOT deben estar en directorios distintos.")
    lab.exigir_ini_instancia(mo, juego, opciones.profile, desde_perfil=True)
    return SesionLectura(aux, destino)


def validate_stage6_config(config: Any, config_path: pathlib.Path, args: argparse.Namespace) -> SesionLectura | None:
    """El startup no puede sustituir rutas admitidas por otras de la configuración."""
    if getattr(args, "__dict__", {}).get("wb315_lectura") is not None:
        return _lectura_gui(config, args)
    if getattr(args, "mode", None) != "stage6":
        return None
    data = _path(args.mo2_root)
    root = data.parent.parent.parent
    if _path(config_path) != root / "controller/home/.sky_claw/config.toml":
        raise ValueError("config fuera de la base canónica")
    values = getattr(config, "_data", config)
    if not data.is_dir() or not _path(data / "portable.txt").is_file() or not _path(args.skyrim_path).is_dir():
        raise ValueError("la instancia portable y el juego deben estar preparados; no se autodetectan")
    for key, expected in {
        "mo2_root": data,
        "skyrim_path": _path(args.skyrim_path),
        "install_dir": _path(args.install_dir),
    }.items():
        if not values.get(key) or _path(values[key]) != expected:
            raise ValueError("config efectiva cambia el binding: " + key)
    for key, value in values.items():
        if (
            isinstance(value, str)
            and value
            and pathlib.Path(value).is_absolute()
            and not _path(value).is_relative_to(root)
        ):
            raise ValueError("ruta de config fuera del laboratorio: " + key)
    return None


def validate_stage6_roots(roots: Any, args: argparse.Namespace) -> None:
    """El INI tampoco puede sustituir las raíces físicas después del preflight."""
    if getattr(args, "mode", None) != "stage6" and getattr(args, "__dict__", {}).get("wb315_lectura") is None:
        return
    data = _path(args.mo2_root)
    for field, expected in {"install_root": data, "data_root": data, "mods_dir": data / "mods"}.items():
        if _path(getattr(roots, field)) != expected:
            raise ValueError("raíces efectivas MO2 distintas del binding: " + field)


def _archive_operator_receipt(receipt: pathlib.Path, history: pathlib.Path) -> None:
    """La respuesta canónica es la última; toda respuesta anterior se preserva primero."""
    lab.scoped(receipt)
    if not receipt.exists():
        return
    _write_operator_bytes(history, receipt.read_bytes())


def _write_operator_bytes(history: pathlib.Path, previous: bytes) -> None:
    lab.scoped(history).parent.mkdir(parents=True, exist_ok=True)
    with _path(history).open("xb") as stream:
        stream.write(previous)
        stream.flush()
        os.fsync(stream.fileno())


def _publish_operator_receipt(receipt: pathlib.Path, history: pathlib.Path, result: dict[str, Any]) -> None:
    """Cada respuesta se guarda antes de publicar atómicamente la última."""
    payload = json.dumps(result, indent=2).encode("utf-8")
    _write_operator_bytes(history, payload)
    lab.scoped(receipt).parent.mkdir(parents=True, exist_ok=True)
    temporary = receipt.with_name(receipt.name + "." + uuid.uuid4().hex + ".tmp")
    with _path(temporary).open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    _path(receipt)
    os.replace(temporary, receipt)


async def _orden_directa_del_operador(_perfil: str) -> None:
    """``--mode stage6`` lo escribe el operador, a mano, en la VM que ``lab.admit`` acaba de admitir: ésa es la aprobación."""


async def run_stage6(ctx: Any, args: argparse.Namespace) -> dict[str, Any]:
    """Invoca la misma receta de la GUI con el servicio abierto por AppContext."""
    from sky_claw.app.orchestrator.dispatcher_dependencies import build_wrye_bash_pipeline

    fase = args.command or "preparar"
    if fase not in {"preparar", "verificar"} or ctx.wrye_bash_service is None:
        raise ValueError("fase inválida o servicio Stage6 no disponible")
    data = _path(ctx.mo2.data_root)
    run_id = data.parent.name
    if (
        data != _path(args.mo2_root)
        or ctx.mo2_profile != "WB315RC"
        or data.name != "mo2"
        or data.parent.parent.name != "instances"
        or str(uuid.UUID(run_id)) != run_id
    ):
        raise ValueError("contexto efectivo no corresponde a la instancia admitida")
    root = data.parent.parent.parent
    await fenced_io(
        lab.admit,
        root,
        frozen=getattr(sys, "frozen", False),
        machine=socket.gethostname(),
        executable=pathlib.Path(sys.executable),
    )
    receipt = lab.scoped(root / "reports" / run_id / "operator-result.json")
    request_id = uuid.uuid4().hex
    history = root / "operator-history" / run_id
    await fenced_io(_archive_operator_receipt, receipt, history / (request_id + "-before.json"))
    execute = build_wrye_bash_pipeline(
        service=ctx.wrye_bash_service,
        default_profile=ctx.mo2_profile,
        aprobar_construccion=_orden_directa_del_operador,
    )
    result = await execute(fase=fase)
    lab.scoped(receipt)
    await fenced_io(_publish_operator_receipt, receipt, history / (request_id + "-response.json"), result)
    return result
