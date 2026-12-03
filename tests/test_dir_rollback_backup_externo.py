"""``DirectoryRollback(backup_dir=...)``: el backup del move-aside vive FUERA del padre del target.

Brief de BodySlide §13.2 C2 / §13.7: el mod de salida de BodySlide vive en ``mods/``, y un
``<mod>.rollback-<nonce>`` hermano dentro de ``mods/`` lo agregaría MO2 al modlist. Con
``backup_dir`` el backup va a ``backup_dir/<nombre del target>``: una ruta determinista que el
journal de publicación registra ANTES del rename.

Propiedad: *el move-aside externo solo se intenta si puede ser un rename atómico y no pisa nada*.
Falla cerrado ANTES de mover el target si ``backup_dir`` no existe, es un enlace, está en otro
volumen o la ruta del backup ya existe. Sin ``backup_dir`` el comportamiento es el de siempre (lo
cubre ``tests/test_dir_rollback.py`` entero).
"""

from __future__ import annotations

import pathlib
import sys

import pytest

from sky_claw.local.tools import _dir_rollback
from sky_claw.local.tools._dir_rollback import DirectoryRollback


@pytest.fixture
def escenario(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    mods = tmp_path / "mods"
    target = mods / "Sky-Claw BodySlide Output"
    target.mkdir(parents=True)
    (target / "meta.ini").write_text("previo", encoding="utf-8")
    backups = tmp_path / ".skyclaw" / "bodyslide" / "backups" / ("a" * 32)
    backups.mkdir(parents=True)
    return target, backups


def _sin_residuos_en_mods(target: pathlib.Path) -> None:
    assert [p.name for p in target.parent.iterdir() if ".rollback-" in p.name] == []


def test_el_backup_previsto_se_conoce_antes_de_entrar(escenario: tuple[pathlib.Path, pathlib.Path]) -> None:
    target, backups = escenario

    rollback = DirectoryRollback(target, backup_dir=backups)

    assert rollback.backup_previsto == backups / target.name
    assert DirectoryRollback(target).backup_previsto is None


async def test_exito_descarta_el_backup_externo_sin_tocar_mods(escenario: tuple[pathlib.Path, pathlib.Path]) -> None:
    target, backups = escenario

    async with DirectoryRollback(target, backup_dir=backups) as rollback:
        assert rollback.backup == backups / target.name
        assert (backups / target.name / "meta.ini").read_text(encoding="utf-8") == "previo"
        _sin_residuos_en_mods(target)
        target.mkdir()
        (target / "meta.ini").write_text("nuevo", encoding="utf-8")

    assert (target / "meta.ini").read_text(encoding="utf-8") == "nuevo"
    assert not (backups / target.name).exists()
    assert rollback.finalization_completed is True


async def test_fallo_restaura_desde_el_backup_externo(escenario: tuple[pathlib.Path, pathlib.Path]) -> None:
    target, backups = escenario

    with pytest.raises(RuntimeError):
        async with DirectoryRollback(target, backup_dir=backups):
            target.mkdir()
            (target / "parcial.nif").write_bytes(b"x")
            raise RuntimeError("falla la publicación")

    assert (target / "meta.ini").read_text(encoding="utf-8") == "previo"
    assert not (target / "parcial.nif").exists()
    assert not (backups / target.name).exists()
    _sin_residuos_en_mods(target)


@pytest.mark.parametrize("caso", ["backup_existe", "backup_dir_ausente", "backup_dir_es_archivo"])
async def test_falla_cerrado_antes_de_mover_el_target(escenario: tuple[pathlib.Path, pathlib.Path], caso: str) -> None:
    target, backups = escenario
    if caso == "backup_existe":
        (backups / target.name).mkdir()
    elif caso == "backup_dir_ausente":
        backups.rmdir()
    else:
        backups.rmdir()
        backups.write_text("x", encoding="utf-8")

    with pytest.raises(OSError):
        async with DirectoryRollback(target, backup_dir=backups):
            pytest.fail("el cuerpo no puede correr")

    assert (target / "meta.ini").read_text(encoding="utf-8") == "previo"


@pytest.mark.skipif(sys.platform == "win32", reason="crear symlinks en Windows exige privilegios")
async def test_un_backup_dir_que_es_enlace_falla_cerrado(
    escenario: tuple[pathlib.Path, pathlib.Path], tmp_path: pathlib.Path
) -> None:
    target, backups = escenario
    real = tmp_path / "real_backups"
    real.mkdir()
    backups.rmdir()
    backups.symlink_to(real, target_is_directory=True)

    with pytest.raises(OSError, match="enlace"):
        async with DirectoryRollback(target, backup_dir=backups):
            pytest.fail("el cuerpo no puede correr")

    assert (target / "meta.ini").read_text(encoding="utf-8") == "previo"
    assert list(real.iterdir()) == []


async def test_otro_volumen_falla_cerrado(
    escenario: tuple[pathlib.Path, pathlib.Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    target, backups = escenario
    real = _dir_rollback._dispositivo

    def _dispositivo(ruta: pathlib.Path) -> int:
        return real(ruta) + (1 if ruta == backups else 0)

    monkeypatch.setattr(_dir_rollback, "_dispositivo", _dispositivo)

    with pytest.raises(OSError, match="volumen"):
        async with DirectoryRollback(target, backup_dir=backups):
            pytest.fail("el cuerpo no puede correr")

    assert (target / "meta.ini").read_text(encoding="utf-8") == "previo"


async def test_primer_run_no_exige_backup_dir(tmp_path: pathlib.Path) -> None:
    """Sin target previo no hay nada que mover: ``backup_dir`` ni se inspecciona."""
    target = tmp_path / "mods" / "Sky-Claw BodySlide Output"
    target.parent.mkdir()

    async with DirectoryRollback(target, backup_dir=tmp_path / "no_existe") as rollback:
        target.mkdir()
        (target / "meta.ini").write_text("nuevo", encoding="utf-8")

    assert rollback.backup is None
    assert (target / "meta.ini").read_text(encoding="utf-8") == "nuevo"
