"""Doble explícito del productor nativo; nunca invoca Win32 ni asigna procesos."""

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.kernel_launch import NativeLaunchError
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import JOB_LIST_V1


class LanzadorNativoFalso:
    containment = JOB_LIST_V1

    def __init__(self):
        self.llamadas = []

    def launch(self, start, *, job_object, executable):
        self.llamadas.append((job_object, executable))
        bitacora = getattr(job_object, "bitacora", None)
        if isinstance(bitacora, list):
            bitacora.append("job_list")
        handle = start()
        fallo = getattr(job_object, "falla_nativa", None)
        if fallo is not None:
            raise NativeLaunchError(str(fallo), process_handle=handle) from fallo
        return handle
