"""Diagnóstico de crashes de Skyrim a partir de los logs que deja el juego.

No confundir con ``crash.log``, que es el registro de errores **de Sky-Claw**: acá solo se leen los que escriben Crash Logger,
Trainwreck, .NET Script Framework y SKSE.

- ``servicio``: por qué se cerró Skyrim. Es la entrada para la GUI y para el agente, y ``diagnostico`` es lo que contesta.
- ``fuentes``: dónde están los logs y si el que se encontró es de la última partida.
- ``lectura``: lee un archivo entero, o dice por qué no. ``formatos`` y ``skse_log`` pasan ese texto a datos (``modelos``).
- ``correlacion``: de qué mod de MO2 es cada cosa que nombra el log.
- ``reglas``: a quién señala, y con cuánta confianza.

**Diagnosticar no puede modificar nada**, porque ningún módulo de este paquete puede escribir: lo congela
``tests/test_crash_juego_solo_lectura.py``. La decisión y la evidencia de cada formato están en el ADR 0021.
"""

from __future__ import annotations

from sky_claw.local.crash_juego.lectura import LogNoLeidoError, leer_crash_log, leer_skse_log, listar_crash_logs

__all__ = ["LogNoLeidoError", "leer_crash_log", "leer_skse_log", "listar_crash_logs"]
