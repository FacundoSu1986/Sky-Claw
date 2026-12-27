"""Pasar de asistido a opt-in conserva el recibo y no pisa evidencia nativa."""

import json
import subprocess
import sys

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab


@pytest.fixture
def proof(tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    folder = tmp_path / "wb315-rc-test/reports/12345678-1234-4234-8234-123456789abc"
    folder.mkdir(parents=True)
    return folder


def test_recibo_asistido_previo_no_impide_un_build_y_se_conserva(proof):
    receipt = b'{"success": false, "message": "pendiente del operador", "pendiente": true}'
    (proof / "operator-result.json").write_bytes(receipt)
    lab._prepare_proof(proof)
    assert (proof / "operator-before-native.json").read_bytes() == receipt
    assert (proof / "operator-result.json").read_bytes() == receipt
    assert json.loads((proof / "native-claim.json").read_bytes())["run_id"] == proof.name


def test_evidencia_nativa_existente_no_se_reemplaza(proof):
    (proof / "report.json").write_bytes(b"evidencia anterior")
    with pytest.raises(ValueError, match="evidencia"):
        lab._prepare_proof(proof)
    assert (proof / "report.json").read_bytes() == b"evidencia anterior"
    assert sorted(p.name for p in proof.iterdir()) == ["report.json"]


def test_reclamo_no_reemplazante_impide_segunda_ejecucion(proof):
    lab._prepare_proof(proof)
    before = (proof / "native-claim.json").read_bytes()
    with pytest.raises(ValueError, match="evidencia"):
        lab._prepare_proof(proof)
    assert (proof / "native-claim.json").read_bytes() == before


def test_recibo_invalido_no_se_usa_como_permiso_de_mutacion(proof):
    (proof / "operator-result.json").write_bytes(b'{"unknown":true}')
    with pytest.raises(ValueError):
        lab._prepare_proof(proof)
    assert not (proof / "native-claim.json").exists()


def test_dos_procesos_que_ven_proof_vacio_no_pueden_reclamarlo_ambos(proof):
    code = """
import pathlib,sys
from sky_claw.local.mo2 import wb315_candidate_lab as lab
proof=pathlib.Path(sys.argv[1]); lab.EVIDENCE=proof.parents[2]
original=pathlib.Path.iterdir
def paused(path):
    entries=list(original(path))
    if path==proof:
        print('ready',flush=True); sys.stdin.readline()
    return iter(entries)
pathlib.Path.iterdir=paused
try:
    lab._prepare_proof(proof)
except (ValueError,FileExistsError):
    print('blocked',flush=True)
else:
    print('winner',flush=True)
"""
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", code, str(proof)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    try:
        for process in processes:
            assert process.stdout.readline().strip() == "ready"
        for process in processes:
            process.stdin.write("go\n")
            process.stdin.flush()
        results = [process.communicate(timeout=15) for process in processes]
        assert all(process.returncode == 0 for process in processes), results
        assert sorted(stdout.strip() for stdout, _ in results) == ["blocked", "winner"]
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
