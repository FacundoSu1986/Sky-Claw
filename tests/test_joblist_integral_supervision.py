"""El segundo fallo del supervisor no interrumpe el resto del teardown."""

import subprocess

from scripts.validation.joblist_integral.supervision import stop_owned_process


async def test_segundo_timeout_se_declara_incierto_sin_escapar():
    class Process:
        terminated = 0

        def wait(self, *, timeout):
            raise subprocess.TimeoutExpired("MO2 propio", timeout)

        def terminate(self):
            self.terminated += 1

    owner = Process()
    exit_code, unknown = await stop_owned_process(owner)
    assert unknown is True
    assert exit_code == "SUPERVISOR_TIMEOUT"
    assert owner.terminated == 1


async def test_fallo_al_terminar_se_declara_incierto_sin_escapar():
    class Process:
        def wait(self, *, timeout):
            raise subprocess.TimeoutExpired("MO2 propio", timeout)

        def terminate(self):
            raise OSError("terminación rechazada")

    exit_code, unknown = await stop_owned_process(Process())
    assert unknown is True
    assert exit_code == "SUPERVISOR_TIMEOUT"
