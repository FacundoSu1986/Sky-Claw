"""Una copia cortada se retira sólo si todo lo escrito pertenece a la operación."""

from __future__ import annotations

import errno
import os

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_respaldo as copias
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as ESP
from tests.test_wb315_prevision import A, B, C, esperado


def llenar_disco(monkeypatch, destino, escritos, al_cortar=None):
    """La unidad se llena cuando ``destino`` ya guardó ``escritos`` bytes. Los demás archivos no fallan."""
    original = os.fsync

    def fsync(fd):
        if not destino.exists() or os.fstat(fd).st_ino != destino.stat().st_ino:
            return original(fd)
        os.ftruncate(fd, escritos)
        if al_cortar is not None:
            al_cortar(fd)
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(destino))

    monkeypatch.setattr(copias.os, "fsync", fsync)


@pytest.fixture
def alta(tmp_path):
    privado = tmp_path / "privado" / ESP
    privado.parent.mkdir()
    privado.write_bytes(esperado((A, B, C)))
    destino = tmp_path / "MO2/mods/Sky-Claw WB315" / ESP
    destino.parent.parent.mkdir(parents=True)
    a = copias.Alta(destino, lab.digest(privado))
    a.crear()
    return a, privado


@pytest.mark.parametrize("escritos", [0, 1, 40])
def test_un_disco_lleno_no_deja_restos_y_permite_repetir(alta, monkeypatch, escritos):
    a, privado = alta
    original = privado.read_bytes()
    with monkeypatch.context() as m:
        llenar_disco(m, a.destino, escritos)
        with pytest.raises(OSError) as error:
            a.copiar(privado)
    assert error.value.errno == errno.ENOSPC
    assert a.destino.read_bytes() == original[:escritos] != original

    a.deshacer()

    assert not a.destino.parent.exists() and privado.read_bytes() == original
    otra = copias.Alta(a.destino, a.sha256)
    otra.crear()
    otra.copiar(privado)
    assert a.destino.read_bytes() == original


@pytest.mark.parametrize(
    "motivo",
    [
        "contenido ajeno",
        "comienzo alterado",
        "sobran bytes",
        "otro archivo",
        "privado cambiado",
        "privado ausente",
        "archivo adicional",
    ],
)
def test_un_resto_que_no_se_puede_atribuir_se_conserva(alta, monkeypatch, motivo, tmp_path):
    a, privado = alta
    original = privado.read_bytes()

    def alterar(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        if motivo == "contenido ajeno":
            os.write(fd, b"otro programa")
        elif motivo == "comienzo alterado":
            os.write(fd, original[:39] + bytes([original[39] ^ 1]))
        elif motivo == "sobran bytes":
            os.write(fd, original + b"\0")

    with monkeypatch.context() as m:
        llenar_disco(m, a.destino, 40, alterar)
        with pytest.raises(OSError):
            a.copiar(privado)
    if motivo == "otro archivo":
        # Mismo nombre y mismos bytes. La identidad del archivo ya no es la que se creó.
        (tmp_path / "ajeno").write_bytes(original[:40])
        (tmp_path / "ajeno").replace(a.destino)
    elif motivo == "privado cambiado":
        privado.write_bytes(original[:40] + b"otro final")
    elif motivo == "privado ausente":
        privado.unlink()
    elif motivo == "archivo adicional":
        (a.destino.parent / "meta.ini").write_bytes(b"[General]\n")
    conservado = {p.name: p.read_bytes() for p in a.destino.parent.iterdir()}

    with pytest.raises((ValueError, OSError)):
        a.deshacer()

    assert conservado == {p.name: p.read_bytes() for p in a.destino.parent.iterdir()}


def test_una_copia_completa_se_retira_aunque_el_privado_ya_no_este(alta):
    """El SHA-256 aprobado alcanza por sí solo. El cotejo con el original es para las copias cortadas."""
    a, privado = alta
    a.copiar(privado)
    privado.unlink()

    a.deshacer()

    assert not a.destino.parent.exists()
