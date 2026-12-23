"""Protección específica WB315 de cinco recursos; no restaura una instancia MO2.

Los inputs/perfil/INI son invariantes después de estabilizar MO2. Un cambio no
atribuible bloquea la recuperación automática. El caller conserva ownership y
persiste cuarentena ante cualquier error; este módulo nunca libera locks.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import pathlib
import shutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from sky_claw.local.mo2 import wb315_lista_ampliada as ampliada
from sky_claw.local.mo2.wrye_bash_contract import _path, wrye_mutation_targets
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

Inventory = dict[str, str]
T = TypeVar("T")


async def fenced_io(operation: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Drena el trabajo off-loop antes de propagar cancelación al owner."""
    return await fenced_task(asyncio.to_thread(operation, *args, **kwargs))


async def fenced_task(operation: Awaitable[T]) -> T:
    """El teardown completo tiene un dueño independiente de cancelaciones del caller."""
    task = asyncio.ensure_future(operation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except BaseException:
            break
    try:
        result = task.result()
    except BaseException as exc:
        if cancelled:
            raise asyncio.CancelledError from exc
        raise
    if cancelled:
        raise asyncio.CancelledError
    return result


def inventory(path: pathlib.Path, *, include_directories: bool = True) -> Inventory:
    """Hashes de archivos físicos; rechaza enlaces, alias y recursos ausentes."""
    path = _path(path)
    if path.is_file():
        info = path.stat()
        if info.st_nlink > 1:
            raise ValueError("hardlink no permitido en recurso transaccional")
        with path.open("rb") as stream:
            return {"": hashlib.file_digest(stream, "sha256").hexdigest()}
    if not path.is_dir():
        raise ValueError("recurso requerido ausente o inválido")

    def enumeration_failed(error: OSError) -> None:
        # os.walk omite errores por defecto: una omisión invalidaría snapshot y rollback.
        raise error

    result = {}
    for folder, dirs, names in os.walk(path, followlinks=False, onerror=enumeration_failed):
        for name in (*dirs, *names):
            _path(pathlib.Path(folder) / name)
        if include_directories:
            for name in dirs:
                result[(pathlib.Path(folder) / name).relative_to(path).as_posix() + "/"] = "directory"
        for name in names:
            source = pathlib.Path(folder) / name
            result[source.relative_to(path).as_posix()] = inventory(source)[""]
    return result


def _copy(source: pathlib.Path, destination: pathlib.Path) -> None:
    _path(source)
    _path(destination)
    if source.is_dir():
        shutil.copytree(source, destination, symlinks=True, copy_function=shutil.copy2)
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def write_receipt(path: pathlib.Path, content: object) -> None:
    """Publica evidencia sin seguir aliases de metadata; deja el temporal si falla."""
    _path(path)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    _path(temporary)
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(content, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    _path(path)
    os.replace(temporary, path)


@dataclass(frozen=True)
class WryeSnapshot:
    before: dict[pathlib.Path, Inventory]
    copies: dict[pathlib.Path, pathlib.Path]
    mutable: tuple[pathlib.Path, ...]
    proof: pathlib.Path


def observe(snapshot: WryeSnapshot) -> dict[pathlib.Path, Inventory]:
    return {p: inventory(p) for p in snapshot.before}


def expected_overwrite(contents: Inventory) -> bool:
    """La receta LL sólo atribuye el ESP; archivos ajenos se conservan en cuarentena."""
    return set(contents) <= {BASHED_PATCH_NAME}


_LOCAL = "local/Skyrim Special Edition/"
_PLUGINS = _LOCAL + "plugins.txt"
_ORDER = _LOCAL + "loadorder.txt"
# La receta 315 no entrega directorios de escritura abiertos: enumerar
# productos de ejecución, incluida la caché COM de Python 3.11 del sidecar.
_OUTPUTS = frozenset(
    {
        "result.json",
        "audit.json",
        "imports.json",
        "patch-log.txt",
        "temp/engine-phase.log",
        "temp/gen_py/",
        "temp/gen_py/3.11/",
        "temp/gen_py/3.11/__init__.py",
        "temp/gen_py/3.11/dicts.dat",
        "temp/wb/",
        "temp/wb/README.md",
        "bash-data/BSA Data/",
        "bash-data/Backups/",
        "bash-data/Backups/" + BASHED_PATCH_NAME,
        "bash-data/Backups/" + BASHED_PATCH_NAME + "f",
        "installers/BSA Cache/",
        "mods/Bash Installers/",
        "mods/Bash Installers/Bain Converters/",
        "mods/Bash Installers/Bain Converters/--Corrupt/",
        "mods/Bash Installers/Bain Converters/--Duplicates/",
    }
)


# El estado previo pertenece a un único orden privado y fija también la
# posición del testigo inactivo. Nunca se aprende de la salida observada.
_PLUGINS_REPRESENTATIVA = "ac0ad16c18822e1c87dfc409413b49f9d2d0d0f87072a3b4962bd3940ce79c2e"


def _reescritura_representativa(original: pathlib.Path, orden: bytes, cc: str | None, actual: str | None) -> bool:
    datos = _path(original / _PLUGINS).read_bytes()
    if hashlib.sha256(datos).hexdigest() != _PLUGINS_REPRESENTATIVA:
        return False
    filas = datos.decode("ascii").splitlines()
    nombres = [n.removeprefix("*") for n in filas]
    sin_primarios = filas[len(ampliada.PRIMARIOS) :]
    return (
        orden == ampliada.lineas(nombres)
        and cc == hashlib.sha256(ampliada.lineas(ampliada.CONTENIDO)).hexdigest()
        and actual == hashlib.sha256(ampliada.lineas((*sin_primarios, BASHED_PATCH_NAME))).hexdigest()
    )


def _plugins_del_motor(before: Inventory, after: Inventory, original: pathlib.Path | None) -> bool:
    """Sólo la copia local, con backup exacto y el ESP agregado SIN asterisco."""
    backup = _PLUGINS + ".bak"
    if not original or _PLUGINS not in before or backup in before or after.get(backup) != before[_PLUGINS]:
        return False
    order = _path(original / _ORDER).read_bytes()
    if hashlib.sha256(order).hexdigest() != before.get(_ORDER):
        return False
    # Las cinco recetas de listas niveladas comparten estos tres ESP. La
    # variante merge-primary-v1 añade exactamente cuatro maestros virtuales.
    # WB315 omite los maestros implícitos al escribir su lista local. No
    # inferir cuáles omitir a partir de una salida potencialmente ajena.
    sources = (b"SkyClawListBase.esp", b"SkyClawFixtureA.esp", b"SkyClawFixtureB.esp")
    masters = (b"Update.esm", b"Dawnguard.esm", b"HearthFires.esm", b"Dragonborn.esm")
    names = tuple(order.splitlines())
    if names not in ((b"Skyrim.esm", *sources), (b"Skyrim.esm", *masters, *sources)):
        if before[_PLUGINS] == _PLUGINS_REPRESENTATIVA:
            return _reescritura_representativa(original, order, before.get("game/Skyrim.ccc"), after.get(_PLUGINS))
        return ampliada.reescritura_local_valida(
            order, before.get("game/Skyrim.ccc"), before[_PLUGINS], after.get(_PLUGINS), BASHED_PATCH_NAME
        )
    if order != b"".join(n + b"\r\n" for n in names):
        return False
    previous = b"".join(b"*" + n + b"\r\n" for n in names)
    patch = BASHED_PATCH_NAME.encode("ascii")
    current = b"".join(b"*" + n + b"\r\n" for n in sources) + patch + b"\r\n"
    return (
        before[_PLUGINS] == hashlib.sha256(previous).hexdigest()
        and after.get(_PLUGINS) == hashlib.sha256(current).hexdigest()
    )


def run_inputs_unchanged(
    before: Inventory,
    after: Inventory,
    *,
    original: pathlib.Path | None = None,
    run_id: str | None = None,
    worker_only: bool = False,
) -> bool:
    """Toda alta o modificación debe corresponder a una salida concreta de esta ejecución."""
    additions = after.keys() - before.keys()
    if before.keys() - after.keys():
        return False
    changed = {name for name, value in before.items() if after[name] != value}
    if run_id:
        additions.discard(f"home/.sky_claw/logs/workers/vfs-worker-{run_id}.log")
    if worker_only:
        # Un rechazo entre launch_ack y tool_started puede dejar sólo este
        # log nuevo. El caller sigue exigiendo worker_exit del Job y Job vacío.
        return not changed and not additions
    if changed or _PLUGINS + ".bak" in additions:
        if changed != {_PLUGINS} or not _plugins_del_motor(before, after, original):
            return False
        additions.discard(_PLUGINS + ".bak")
    return additions <= _OUTPUTS


def cambios_de_overwrite_validos(before: Inventory, after: Inventory, *, tool_started: bool) -> bool:
    """La evidencia de apertura y el nombre son necesarios. Jamás retirar un ESP preexistente alterado."""
    if before == after:
        return True
    return (
        tool_started is True
        and BASHED_PATCH_NAME not in before
        and after.keys() - before.keys() == {BASHED_PATCH_NAME}
        and all(after.get(k) == v for k, v in before.items())
    )


def capture(
    *, run: pathlib.Path, data: pathlib.Path, profile: str, proof: pathlib.Path, assert_owned: Callable[[], None]
) -> WryeSnapshot:
    """Copia bajo ownership, verifica cada copia y vuelve a leer todos los inputs."""
    assert_owned()
    run, data, proof = _path(run), _path(data), _path(proof)
    targets = wrye_mutation_targets(run, data, profile)
    lab = run.parent.parent
    if not all(p.is_relative_to(lab) for p in (*targets, proof)) or any(
        p == proof or p in proof.parents or proof in p.parents for p in targets
    ):
        raise ValueError("snapshot fuera de scope o solapado")
    before = {p: inventory(p) for p in targets}
    copies = {}
    (proof / "snapshot").mkdir(parents=True, exist_ok=False)
    for index, target in enumerate(targets):
        assert_owned()
        destination = proof / "snapshot" / str(index)
        _copy(target, destination)
        if inventory(destination) != before[target]:
            raise ValueError("snapshot incompleto o inconsistente")
        copies[target] = destination
    snapshot = WryeSnapshot(before, copies, targets[:2], proof)
    assert_owned()
    if observe(snapshot) != before:
        raise ValueError("recursos cambiaron durante snapshot")
    receipt = {str(p): {"before": before[p], "copy": str(copies[p]), "mutable": p in snapshot.mutable} for p in targets}
    write_receipt(proof / "snapshot.json", receipt)
    return snapshot


def restore(
    snapshot: WryeSnapshot,
    *,
    expected_post: dict[pathlib.Path, Inventory],
    assert_owned: Callable[[], None],
    allow_restore: Callable[[], bool],
    tool_started: bool = False,
) -> None:
    """Restaura sólo recursos privados; conserva pre/postimágenes ante fallo parcial."""

    def authority() -> None:
        assert_owned()
        if not allow_restore():
            raise ValueError("terminación/ownership no confirman recuperación segura")

    authority()
    for target, before in snapshot.before.items():
        if inventory(snapshot.copies[target]) != before:
            raise ValueError("snapshot corrupto o incompleto")
    if observe(snapshot) != expected_post:
        raise ValueError("postimagen cambió antes de recuperar")
    run = snapshot.mutable[0]
    overwrite = snapshot.mutable[1]
    if not cambios_de_overwrite_validos(
        snapshot.before[overwrite], expected_post[overwrite], tool_started=tool_started
    ):
        raise ValueError("cambio de overwrite ajeno a la ejecución")
    if not run_inputs_unchanged(
        snapshot.before[run],
        expected_post[run],
        original=snapshot.copies[run],
        run_id=run.name,
        worker_only=tool_started is not True,
    ):
        raise ValueError("input del run cambió; preservar y reconciliar")
    for target in snapshot.before.keys() - set(snapshot.mutable):
        if expected_post[target] != snapshot.before[target]:
            raise ValueError("input/perfil inmutable cambió; preservar y reconciliar")
    # Preparar copias verificadas antes de tocar el primer destino vivo.
    stage = snapshot.proof / "restore-stage"
    stage.mkdir(exist_ok=False)
    for index, target in enumerate(snapshot.mutable):
        _copy(snapshot.copies[target], stage / str(index))
        if inventory(stage / str(index)) != snapshot.before[target]:
            raise ValueError("snapshot de recuperación inconsistente")
    failed = snapshot.proof / "failed-targets"
    failed.mkdir(exist_ok=False)
    # La copia y cada publicación abren una ventana de carrera. Antes de cada
    # cambio se verifica el conjunto, incluidos el otro destino y las imágenes
    # ya apartadas. Si se corta, conservar tanto el original como el progreso.
    expected: dict[pathlib.Path, Inventory | None] = dict(expected_post)
    for target, copy in snapshot.copies.items():
        expected[copy] = snapshot.before[target]
    for index, target in enumerate(snapshot.mutable):
        expected[stage / str(index)] = snapshot.before[target]
        expected[failed / str(index)] = None

    def verify_boundary() -> None:
        authority()
        for path, contents in expected.items():
            if contents is not None:
                if inventory(path) != contents:
                    raise ValueError("postimagen o snapshot cambió durante recuperación")
            else:
                try:
                    _path(path).lstat()
                except FileNotFoundError:
                    continue
                raise ValueError("destino ocupado durante recuperación")
        authority()

    progress = []
    for index, target in enumerate(snapshot.mutable):
        discarded, prepared = failed / str(index), stage / str(index)
        verify_boundary()
        _path(target).rename(_path(discarded))
        expected[target] = None
        expected[discarded] = expected_post[target]
        progress.append({"target": str(target), "moved": True, "restored": False})
        write_receipt(snapshot.proof / "restore-progress.json", progress)

        verify_boundary()
        _path(prepared).rename(_path(target))
        expected[target] = snapshot.before[target]
        expected[prepared] = None
        progress[-1]["restored"] = True
        write_receipt(snapshot.proof / "restore-progress.json", progress)
    verify_boundary()
    if observe(snapshot) != snapshot.before:
        raise ValueError("recuperación parcial o invariancia perdida")
