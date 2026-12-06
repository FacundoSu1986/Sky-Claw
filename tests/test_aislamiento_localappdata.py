"""El perfil aislado no snapshotea ni restaura archivos del ``%LOCALAPPDATA%`` REAL del host.

Incidente F0 (2026-11-29, auditoría D-01 §R7.5.13): un arnés con ``HOME`` aislado y ``LOCALAPPDATA`` sin
redirigir corrió tres ``loot_sort`` que snapshotearon y restauraron el ``plugins.txt``/``loadorder.txt`` real del
operador. La propiedad: *el aislamiento solo protege si TODOS los accesos participan*; por eso la guarda vive en
``FileSnapshotManager`` —el único sumidero de toda copia de/hacia un target— y no en cada servicio. El ancla por AST
congela qué métodos copian y exige que cada uno pase por la guarda.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw import aislamiento
from sky_claw.app.db import snapshot_manager as sm
from sky_claw.app.db.journal import JournalSnapshotError
from sky_claw.app.db.snapshot_manager import FileSnapshotManager


@pytest.fixture
def host(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Simula el LOCALAPPDATA real del host (Known Folder) bajo ``tmp_path``."""
    real = tmp_path / "host_localappdata"
    (real / "Skyrim Special Edition").mkdir(parents=True)
    monkeypatch.setattr(sm, "_localappdata_del_host", lambda: real)
    return real


async def _manager(tmp_path: pathlib.Path) -> FileSnapshotManager:
    manager = FileSnapshotManager(snapshot_dir=tmp_path / "snapshots")
    await manager.initialize()
    return manager


@pytest.mark.parametrize("metodo", ["create_snapshot", "create_snapshot_sync"])
async def test_aislado_no_snapshotea_el_localappdata_real(
    tmp_path: pathlib.Path, host: pathlib.Path, monkeypatch: pytest.MonkeyPatch, metodo: str
) -> None:
    # Arrange
    monkeypatch.setenv(aislamiento.ENV_PERFIL_AISLADO, "1")
    plugins = host / "Skyrim Special Edition" / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n", encoding="utf-8")
    manager = await _manager(tmp_path)

    # Act / Assert
    with pytest.raises(sm.LocalAppDataDelHostEnAislamientoError):
        await getattr(manager, metodo)(plugins)
    assert not list((tmp_path / "snapshots").rglob("*plugins.txt*"))


async def test_aislado_no_restaura_sobre_el_localappdata_real(
    tmp_path: pathlib.Path, host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: snapshot legítimo de un archivo del rig, restore dirigido al host.
    origen = tmp_path / "rig" / "plugins.txt"
    origen.parent.mkdir()
    origen.write_text("*Rig.esm\n", encoding="utf-8")
    manager = await _manager(tmp_path)
    snap = await manager.create_snapshot(origen)
    destino = host / "Skyrim Special Edition" / "plugins.txt"
    destino.write_text("*Original.esm\n", encoding="utf-8")
    monkeypatch.setenv(aislamiento.ENV_PERFIL_AISLADO, "1")

    # Act / Assert
    with pytest.raises(sm.LocalAppDataDelHostEnAislamientoError):
        await manager.restore_snapshot(snap.snapshot_path, destino)
    assert destino.read_text(encoding="utf-8") == "*Original.esm\n"


def test_el_error_es_un_fallo_de_snapshot() -> None:
    # Los servicios ya tratan JournalSnapshotError como fallo antes de mutar (el lock libera y propaga).
    assert issubclass(sm.LocalAppDataDelHostEnAislamientoError, JournalSnapshotError)


async def test_aislado_con_localappdata_redirigido_snapshotea_normal(
    tmp_path: pathlib.Path, host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(aislamiento.ENV_PERFIL_AISLADO, "1")
    redirigido = tmp_path / "perfil" / "localappdata" / "Skyrim Special Edition" / "plugins.txt"
    redirigido.parent.mkdir(parents=True)
    redirigido.write_text("*Skyrim.esm\n", encoding="utf-8")
    manager = await _manager(tmp_path)

    snap = await manager.create_snapshot(redirigido)

    assert pathlib.Path(snap.snapshot_path).is_file()


async def test_sin_aislamiento_el_host_sigue_siendo_target(
    tmp_path: pathlib.Path, host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Producción: LOOT sin VFS reescribe el LOCALAPPDATA real y DEBE snapshotearlo.
    monkeypatch.delenv(aislamiento.ENV_PERFIL_AISLADO, raising=False)
    plugins = host / "Skyrim Special Edition" / "plugins.txt"
    plugins.write_text("*Skyrim.esm\n", encoding="utf-8")
    manager = await _manager(tmp_path)

    snap = await manager.create_snapshot(plugins)

    assert pathlib.Path(snap.snapshot_path).is_file()


async def test_aislado_el_temp_del_host_no_es_perfil_del_operador(
    tmp_path: pathlib.Path, host: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # En Windows TEMP vive en <LocalAppData>\\Temp: los laboratorios del rig y el tmp_path de pytest están ahí.
    monkeypatch.setenv(aislamiento.ENV_PERFIL_AISLADO, "1")
    lab = host / "Temp" / "dbg_lab" / "mo2" / "profiles" / "Default" / "plugins.txt"
    lab.parent.mkdir(parents=True)
    lab.write_text("*Skyrim.esm\n", encoding="utf-8")
    manager = await _manager(tmp_path)

    snap = await manager.create_snapshot(lab)

    assert pathlib.Path(snap.snapshot_path).is_file()
    assert sm.toca_localappdata_del_host(host / "Skyrim Special Edition" / "plugins.txt") is True
    assert sm.toca_localappdata_del_host(host / "Tempo" / "x.txt") is True


@pytest.mark.parametrize("bajo_temp", [False, True])
async def test_aislado_un_enlace_al_perfil_real_no_esquiva_la_guarda(
    tmp_path: pathlib.Path, host: pathlib.Path, monkeypatch: pytest.MonkeyPatch, bajo_temp: bool
) -> None:
    # Review Codex #1090 (P1): ``abspath`` no resuelve enlaces y ``copy2`` los sigue.
    destino_real = host / "Skyrim Special Edition"
    (destino_real / "plugins.txt").write_text("*Original.esm\n", encoding="utf-8")
    padre = (host / "Temp") if bajo_temp else (tmp_path / "rig")
    padre.mkdir(parents=True, exist_ok=True)
    enlace = padre / "alias"
    try:
        enlace.symlink_to(destino_real, target_is_directory=True)
    except OSError:
        pytest.skip("crear symlinks exige privilegio en esta plataforma")
    monkeypatch.setenv(aislamiento.ENV_PERFIL_AISLADO, "1")
    manager = await _manager(tmp_path)

    with pytest.raises(sm.LocalAppDataDelHostEnAislamientoError):
        await manager.create_snapshot(enlace / "plugins.txt")
    assert sm.toca_localappdata_del_host(enlace / "plugins.txt") is True


def test_aislado_sin_poder_determinar_el_host_falla_cerrado(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(aislamiento.ENV_PERFIL_AISLADO, "1")
    monkeypatch.setattr(sm, "_localappdata_del_host", lambda: sm.HOST_INDETERMINADO)

    assert sm.toca_localappdata_del_host(tmp_path / "x.txt") is True


def test_sin_known_folder_no_hay_host_que_proteger(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # POSIX: no existe un LOCALAPPDATA de Windows del operador; la guarda no bloquea.
    monkeypatch.setenv(aislamiento.ENV_PERFIL_AISLADO, "1")
    monkeypatch.setattr(sm, "_localappdata_del_host", lambda: None)

    assert sm.toca_localappdata_del_host(tmp_path / "x.txt") is False


def test_todo_metodo_que_copia_un_target_pasa_por_la_guarda() -> None:
    """Ancla enumerativa: los métodos de FileSnapshotManager que llaman a ``shutil.copy2`` quedan congelados y
    cada uno invoca ``_exigir_fuera_del_localappdata_del_host``. Un copiador nuevo rompe el ancla hasta decidir
    su receta."""
    arbol = ast.parse(pathlib.Path(sm.__file__).read_text(encoding="utf-8"))
    clase = next(n for n in arbol.body if isinstance(n, ast.ClassDef) and n.name == "FileSnapshotManager")
    copiadores: dict[str, bool] = {}
    for fn in clase.body:
        if not isinstance(fn, ast.AsyncFunctionDef | ast.FunctionDef):
            continue
        nombres = {ast.unparse(n.func) if isinstance(n, ast.Call) else ast.unparse(n) for n in ast.walk(fn)}
        if any("copy2" in nombre for nombre in nombres):
            copiadores[fn.name] = any(
                isinstance(n, ast.Call) and ast.unparse(n.func).endswith("_exigir_fuera_del_localappdata_del_host")
                for n in ast.walk(fn)
            )
    assert copiadores == {"create_snapshot": True, "create_snapshot_sync": True, "restore_snapshot": True}


@pytest.mark.parametrize(
    ("perfil", "efectiva", "esperado"),
    [
        # Caso del rig D-01 en CI Windows: el entorno redirigido deja sin respuesta a la Known Folder, pero el
        # perfil de la CUENTA (token) sigue contestando: la guarda protege, no cae en indeterminado.
        ("C:/Users/op", None, ("C:/Users/op/AppData/Local",)),
        ("C:/Users/op", "D:/Redirigida", ("C:/Users/op/AppData/Local", "D:/Redirigida")),
        (None, "D:/Redirigida", ("D:/Redirigida",)),
        (None, None, "indeterminado"),
    ],
)
def test_las_bases_del_host_combinan_cuenta_y_known_folder(
    monkeypatch: pytest.MonkeyPatch, perfil: str | None, efectiva: str | None, esperado: object
) -> None:
    from sky_claw.app.security import known_folders

    monkeypatch.setattr(known_folders, "plataforma_resuelve_known_folders", lambda: True)
    monkeypatch.setattr(
        known_folders,
        "directorio_de_perfil_de_la_cuenta",
        lambda: pathlib.PureWindowsPath(perfil) if perfil else None,
    )
    monkeypatch.setattr(
        known_folders,
        "resolver_localappdata_efectiva",
        lambda: pathlib.PureWindowsPath(efectiva) if efectiva else None,
    )

    bases = sm._localappdata_del_host()

    if esperado == "indeterminado":
        assert bases is sm.HOST_INDETERMINADO
    else:
        assert bases == tuple(pathlib.PureWindowsPath(b) for b in esperado)  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("\\\\?\\C:\\Users\\op\\AppData\\Local\\x.txt", "C:\\Users\\op\\AppData\\Local\\x.txt"),
        ("\\\\?\\unc\\srv\\share\\x.txt", "\\\\srv\\share\\x.txt"),
        ("//?/C:/Users/op/AppData/Local/x.txt", "C:/Users/op/AppData/Local/x.txt"),
        ("C:\\Users\\op\\x.txt", "C:\\Users\\op\\x.txt"),
    ],
)
def test_una_ruta_verbatim_no_esquiva_la_guarda(entrada: str, esperado: str) -> None:
    # Review CodeRabbit #1090: ``ntpath.realpath`` conserva ``\\?\`` si la entrada lo trae; sin quitarlo, la base
    # del host (sin prefijo) no figura entre los ``parents`` de la candidata y la guarda no contiene.
    assert sm._sin_prefijo_verbatim(entrada) == esperado
    assert (
        pathlib.PureWindowsPath("C:/Users/op/AppData/Local")
        in pathlib.PureWindowsPath(sm._sin_prefijo_verbatim("\\\\?\\C:\\Users\\op\\AppData\\Local\\x.txt")).parents
    )
