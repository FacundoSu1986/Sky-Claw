"""Los recibos del arnés pueden observarse mientras el creador aún escribe."""

from pathlib import Path
from unittest.mock import Mock

from tests.test_vfs_job_containment_windows import wait_file


def test_espera_un_documento_completo_y_no_solo_la_existencia(tmp_path, monkeypatch):
    path = tmp_path / "receipt.json"
    path.write_text('{"member":')
    read = Mock(side_effect=['{"member":', '{"member":1}'])
    monkeypatch.setattr(Path, "read_text", read)
    assert wait_file(path) == {"member": 1}
    assert read.call_count == 2
