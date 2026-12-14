"""Sandbox del ejecutable de LOOT (PR #171 follow-up), desde el servicio único.

Vector original (Codex P1, mismo que Pandora/BodySlide en #171): ``loot_exe`` sale
de la config editable por el usuario, así que un ``LOOTRunner`` standalone tiene
que recibir el ``PathValidator`` para validar el binario antes de lanzar el
subprocess.

Antes, el handler del agente armaba ese runner por su cuenta cuando no le
inyectaban uno, y resolvía el exe en cada llamada (``_resolve_loot_exe``). En
producción ese camino no corría nunca —``AppContext`` siempre le pasaba el runner
VFS—, pero era un asa para lanzar LOOT fuera de la USVFS. Con el servicio único
(``tests/test_loot_servicio_unico.py``) el agente ya no arma runners. Quedan dos
propiedades, y se anclan acá:

1. La instancia productiva no puede lanzar LOOT standalone: ``require_vfs=True``
   y el runner VFS del arranque.
2. El único runner standalone que queda (el del servicio, para el supervisor
   standalone/tests) recibe el validador del sandbox.

La instalación de LOOT a mitad de sesión la recoge el rearmado del runner VFS
(P10d), que relee la config en cada sort; su ancla vive en
``tests/test_loot_y_mo2_detectados.py``.
"""

from __future__ import annotations

import ast
import pathlib
from unittest.mock import MagicMock, patch

import pytest

from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.loot.cli import LOOTNotFoundError
from sky_claw.local.tools.loot_service import LootSortingService

RAIZ = pathlib.Path(__file__).resolve().parents[1]


def _construccion_productiva() -> ast.Call:
    arbol = ast.parse((RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    (llamada,) = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "LootSortingService"
    ]
    return llamada


def _kwarg(llamada: ast.Call, nombre: str) -> ast.expr:
    (valor,) = [kw.value for kw in llamada.keywords if kw.arg == nombre]
    return valor


def test_la_instancia_productiva_no_puede_lanzar_loot_standalone() -> None:
    llamada = _construccion_productiva()

    require_vfs = _kwarg(llamada, "require_vfs")
    assert isinstance(require_vfs, ast.Constant) and require_vfs.value is True
    runner = _kwarg(llamada, "loot_runner")
    assert isinstance(runner, ast.Name) and runner.id == "vfs_loot_runner"
    # El validador del sandbox de la sesión, no el de rollback (backup-only).
    validador = _kwarg(llamada, "path_validator")
    assert isinstance(validador, ast.Name) and validador.id == "validator"


def test_con_require_vfs_el_servicio_rechaza_el_subprocess_standalone(tmp_path: pathlib.Path) -> None:
    """Sin runner VFS ni broker, el servicio productivo falla cerrado en vez de
    armar un ``LOOTRunner`` standalone con el exe de la config."""
    resolver = MagicMock()
    resolver.get_skyrim_path.return_value = tmp_path / "Skyrim"
    resolver.get_loot_exe.return_value = tmp_path / "loot.exe"
    servicio = LootSortingService(
        snapshot_manager=FileSnapshotManager(tmp_path / "snapshots"),
        path_resolver=resolver,
        path_validator=MagicMock(),
        require_vfs=True,
    )

    with (
        patch("sky_claw.local.tools.loot_service.LOOTRunner") as runner_cls,
        pytest.raises(LOOTNotFoundError, match="F8"),
    ):
        servicio._ensure_loot_runner("Default")

    runner_cls.assert_not_called()


def test_el_runner_standalone_del_servicio_recibe_el_validador(tmp_path: pathlib.Path) -> None:
    """Fuera de producción (supervisor standalone/tests), el runner que arma el
    servicio valida el exe contra el sandbox antes de lanzar nada."""
    resolver = MagicMock()
    resolver.get_skyrim_path.return_value = tmp_path / "Skyrim"
    resolver.get_loot_exe.return_value = tmp_path / "loot.exe"
    validador = MagicMock()
    servicio = LootSortingService(
        snapshot_manager=FileSnapshotManager(tmp_path / "snapshots"),
        path_resolver=resolver,
        path_validator=validador,
    )

    with patch("sky_claw.local.tools.loot_service.LOOTRunner") as runner_cls:
        servicio._ensure_loot_runner("Default")

    runner_cls.assert_called_once()
    assert runner_cls.call_args.kwargs["path_validator"] is validador
