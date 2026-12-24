"""Parallax desatendido: decidir si una corrida SIRVE, no sólo si terminó.

Esta capa **consume artefactos** —el informe del generador y los archivos de salida— y no
importa nada de ``sky_claw.local.native_parallax``: el generador puede cambiar por dentro sin
redefinir en silencio qué significa "listo" (ver ``AGENTS.md``).

**El punto de entrada es ``decidir_corrida(ruta_informe, raiz_de_salida)``** (o
``python -m sky_claw.local.parallax_unattended <informe> <raiz>``): lee el informe en el borde y ejecuta la
secuencia completa. No se recompone a mano; un test lo ancla por AST.

El orden de uso en una corrida desatendida es siempre el mismo, y las piezas no son
intercambiables:

1. ``dictar(informe)`` — ¿el informe se sostiene y nada quedó en revisión?
2. ``auditar(informe, raiz)`` — ¿cada artefacto declarado está en disco y tiene relieve?
3. ``combinar(decision, auditoria)`` — veredicto final: el del informe, degradado por el disco.
4. ``codigo_de_salida(final)`` — 0 sólo con ``PASS``.

Saltearse el paso 3 deja un lote ``PASS`` con artefactos planos, que es el defecto que esta
capa existe para cerrar.
"""

from __future__ import annotations

from .auditor import (
    HALLAZGOS_DE_FALLA,
    HALLAZGOS_DE_INCONSISTENCIA,
    HALLAZGOS_DE_REVISION,
    SD_MINIMA,
    CabeceraDDS,
    CodigoDeHallazgo,
    Hallazgo,
    InformeDeAuditoria,
    auditar,
    codigos,
)
from .composicion import combinar
from .corrida import decidir_corrida
from .veredicto import (
    AVISOS_DEL_PERFIL_CONOCIDOS,
    CODIGOS_DE_SALIDA,
    EFECTOS_CONOCIDOS,
    EFECTOS_FALLIDOS,
    EFECTOS_QUE_DEJAN_ARCHIVO,
    ESTADOS_CONOCIDOS,
    ESTADOS_DE_CORRIDA_CONOCIDOS,
    MOTIVOS_DE_FALLA,
    MOTIVOS_DE_INCONSISTENCIA,
    MOTIVOS_DE_REVISION,
    VEREDICTOS_CONOCIDOS,
    VERSIONES_DEL_LOTE_CONOCIDAS,
    CorridaDelInforme,
    DecisionDelLote,
    MotivoDelLote,
    VeredictoDelLote,
    codigo_de_salida,
    dictar,
)

__all__ = [
    "AVISOS_DEL_PERFIL_CONOCIDOS",
    "CODIGOS_DE_SALIDA",
    "EFECTOS_CONOCIDOS",
    "EFECTOS_FALLIDOS",
    "EFECTOS_QUE_DEJAN_ARCHIVO",
    "ESTADOS_CONOCIDOS",
    "ESTADOS_DE_CORRIDA_CONOCIDOS",
    "HALLAZGOS_DE_FALLA",
    "HALLAZGOS_DE_INCONSISTENCIA",
    "HALLAZGOS_DE_REVISION",
    "MOTIVOS_DE_FALLA",
    "MOTIVOS_DE_INCONSISTENCIA",
    "MOTIVOS_DE_REVISION",
    "SD_MINIMA",
    "VEREDICTOS_CONOCIDOS",
    "VERSIONES_DEL_LOTE_CONOCIDAS",
    "CabeceraDDS",
    "CodigoDeHallazgo",
    "CorridaDelInforme",
    "DecisionDelLote",
    "Hallazgo",
    "InformeDeAuditoria",
    "MotivoDelLote",
    "VeredictoDelLote",
    "auditar",
    "codigo_de_salida",
    "codigos",
    "combinar",
    "decidir_corrida",
    "dictar",
]
