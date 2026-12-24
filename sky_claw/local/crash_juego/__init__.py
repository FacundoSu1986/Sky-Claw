"""Diagnóstico de crashes de Skyrim a partir de los logs que deja el juego.

No confundir con ``crash.log``, que es el registro de errores **de Sky-Claw**: acá solo se leen los que escriben Crash Logger,
Trainwreck, .NET Script Framework y SKSE.

- ``lectura``: encuentra y lee los archivos; es la entrada del paquete.
- ``formatos`` y ``skse_log``: del texto a datos, sin tocar el disco.
- ``correlacion``: de qué mod de MO2 es cada cosa que nombra el log.
- ``modelos``: qué se puede afirmar y por qué motivos no.

**Diagnosticar no puede modificar nada**, porque ningún módulo de este paquete puede escribir: lo congela
``tests/test_crash_juego_solo_lectura.py``. La decisión y la evidencia de cada formato están en el ADR 0021.
"""

from __future__ import annotations

from sky_claw.local.crash_juego.lectura import LogNoLeidoError, leer_crash_log, leer_skse_log, listar_crash_logs

__all__ = ["LogNoLeidoError", "leer_crash_log", "leer_skse_log", "listar_crash_logs"]
