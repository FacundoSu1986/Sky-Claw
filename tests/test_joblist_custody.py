"""La custodia enumera todos los marcadores, incluidos subdirectorios."""

import hashlib

import pytest
from scripts.validation.joblist_integral.custody import verify_quarantine_history


def test_encuentra_el_marcador_historico_anidado(tmp_path):
    path = tmp_path / "instancia" / "sesion" / "original.quarantine"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"historico")
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    assert verify_quarantine_history(tmp_path, pin) == {"instancia/sesion/original.quarantine": pin}


def test_no_acepta_dos_marcadores_con_el_mismo_nombre(tmp_path):
    for name in ("a", "b"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "original.quarantine").write_bytes(b"historico")
    with pytest.raises(ValueError):
        verify_quarantine_history(tmp_path, hashlib.sha256(b"historico").hexdigest())


@pytest.mark.parametrize("content", [None, b"alterado"])
def test_rechaza_historia_ausente_o_modificada(tmp_path, content):
    if content is not None:
        (tmp_path / "original.quarantine").write_bytes(content)
    with pytest.raises(ValueError):
        verify_quarantine_history(tmp_path, hashlib.sha256(b"historico").hexdigest())
