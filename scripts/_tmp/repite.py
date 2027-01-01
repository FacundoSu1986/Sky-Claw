"""TEMPORAL: repite cada test con la máquina cargada. No va al PR."""
import subprocess, sys
N = 40
def pytest_generate_tests(metafunc):
    metafunc.fixturenames.append("vuelta"); metafunc.parametrize("vuelta", range(N))
def pytest_sessionstart(session):
    session.config._carga = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(8)]
def pytest_sessionfinish(session):
    for c in session.config._carga: c.kill()
