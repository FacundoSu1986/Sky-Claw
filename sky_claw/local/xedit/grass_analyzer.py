"""GrassAnalyzer — diagnóstico xEdit para el pipeline de grass cache (PR-2).

Consume el output pipe-delimited de los dos scripts Pascal bundleados
(``list_grass_worldspaces.pas`` y ``list_zero_bound_grass.pas``) — mismo
contrato y patrón que ``ConflictAnalyzer`` ← ``list_all_conflicts.pas``:
parsers puros module-level + una clase async con el runner inyectado.

Disciplinas heredadas:
- **Lección #226**: si xEdit no terminó bien, se lanza — jamás se construye un
  reporte del stdout parcial ("sin worldspaces" falso haría que el precache
  saltee regiones enteras en silencio).
- **SUMMARY obligatorio y consistente**: exit 0 no garantiza que el script
  llegó a ``Finalize``; el conteo cruzado detecta stdout truncado/entrelazado.
- Los prefijos de línea y las claves del SUMMARY están anclados contra los
  ``.pas`` por ``tests/test_grass_scripts_sync.py`` (patrón T-08).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from sky_claw.local.xedit.conflict_analyzer import parse_summary_line

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sky_claw.local.xedit.output_parser import XEditResult
    from sky_claw.local.xedit.script_staging import StagedScript


class GrassXEditRunnerProtocol(Protocol):
    """Interfaz mínima que consume :class:`GrassAnalyzer` (brokered o doble de test)."""

    async def ensure_scripts_staged(self, script_names: Sequence[str]) -> list[StagedScript]: ...

    async def run_script(
        self,
        script_name: str,
        plugins: list[str],
        *,
        timeout: int | None = None,
    ) -> XEditResult: ...


logger = logging.getLogger(__name__)

#: Prefijos de línea emitidos por los scripts (anclados por el sync test).
WSGRASS_PREFIX = "WSGRASS|"
WSNOGRASS_PREFIX = "WSNOGRASS|"
ZEROBOUND_PREFIX = "ZEROBOUND|"

#: Nombres de los scripts bundleados (en ``sky_claw/local/xedit/scripts/``).
SCRIPT_WORLDSPACES = "list_grass_worldspaces.pas"
SCRIPT_ZERO_BOUNDS = "list_zero_bound_grass.pas"

#: FormID de 8 hex exactos (local a propósito: no acoplarse a privados ajenos).
_FORMID_RE = re.compile(r"^[0-9A-Fa-f]{8}$")

#: Prefijo de timestamp que algunos builds de xEdit anteponen a AddMessage.
_TIMESTAMP_PREFIX_RE = re.compile(r"^\[\d{1,2}:\d{2}(?::\d{2})?\]\s+")

#: Razones válidas de un hallazgo ZEROBOUND (espejo del .pas).
_ZERO_BOUND_REASONS = frozenset({"zeros", "missing"})


@dataclass(frozen=True)
class GrassWorldspace:
    """Un worldspace con pasto reportado por el script."""

    form_id: str
    editor_id: str  # puede ser "" (WRLD sin EDID)
    plugin: str


@dataclass
class GrassWorldspaceReport:
    """Reporte completo del scan de worldspaces con pasto."""

    worldspaces: list[GrassWorldspace]
    summary: dict[str, int]
    no_grass_worldspaces: list[GrassWorldspace] = field(default_factory=list)

    @property
    def editor_ids(self) -> list[str]:
        """Payload para ``OnlyPregenerateWorldSpaces``: dedup, orden del script,
        sin vacíos. NO filtra test-worlds — eso es de capas superiores."""
        vistos: set[str] = set()
        resultado: list[str] = []
        for ws in self.worldspaces:
            if ws.editor_id and ws.editor_id not in vistos:
                vistos.add(ws.editor_id)
                resultado.append(ws.editor_id)
        return resultado

    @property
    def no_grass_editor_ids(self) -> list[str]:
        """EditorIDs de worldspaces cuyo WRLD ganador tiene el flag ``No Grass``."""
        vistos: set[str] = set()
        resultado: list[str] = []
        for ws in self.no_grass_worldspaces:
            if ws.editor_id and ws.editor_id not in vistos:
                vistos.add(ws.editor_id)
                resultado.append(ws.editor_id)
        return resultado

    @property
    def alcance_w(self) -> tuple[str, ...]:
        """Conjunto efectivo W: worldspaces con pasto excluyendo ``No Grass`` por FormID."""
        return calcular_alcance(self).mundos

    def to_dict(self) -> dict[str, Any]:
        """Serialización para GUI/LLM (JSON-safe)."""
        return {
            "worldspaces": [
                {"form_id": ws.form_id, "editor_id": ws.editor_id, "plugin": ws.plugin} for ws in self.worldspaces
            ],
            "no_grass_worldspaces": [
                {"form_id": ws.form_id, "editor_id": ws.editor_id, "plugin": ws.plugin}
                for ws in self.no_grass_worldspaces
            ],
            "editor_ids": self.editor_ids,
            "alcance_w": list(self.alcance_w),
            "summary": dict(self.summary),
        }


@dataclass(frozen=True, slots=True)
class AlcanceDeGeneracion:
    """Los mundos que se le piden a NGIO (W) y, de los que tienen pasto o el flag, por qué quedó afuera cada uno.

    Certificar exige artefactos de CADA mundo pedido: pedir uno que el juego va a saltear deja la corrida —de
    horas— sin certificado. Por eso el alcance descuenta todo lo que hace que NGIO no lo recorra.

    Attributes:
        mundos: W, en el orden del script y sin repetidos.
        sin_pasto_por_plugin: Mundos con ``No Grass`` en el WRLD ganador que nadie vuelve a habilitar.
        sin_pasto_por_gch: Mundos que ``ForceNoGrassWorlds`` de Grass Cache Helper NG apaga.
        salteados_por_ngio: Mundos en ``Skip-pregenerate-world-spaces``. Se respeta acá: con una lista de mundos
            pedidos NGIO 2.3 ignora la de salteados, así que dejarla en el INI no alcanza.
    """

    mundos: tuple[str, ...]
    sin_pasto_por_plugin: tuple[str, ...] = ()
    sin_pasto_por_gch: tuple[str, ...] = ()
    salteados_por_ngio: tuple[str, ...] = ()


def calcular_alcance(
    informe: GrassWorldspaceReport,
    *,
    forzados: Sequence[str] = (),
    apagados: Sequence[str] = (),
    salteados: Sequence[str] = (),
) -> AlcanceDeGeneracion:
    """W = {con pasto y sin ``No Grass``} ∪ ({``No Grass``} ∩ *forzados*) − *apagados* − *salteados*.

    Args:
        informe: Lo que leyó xEdit del load order.
        forzados: ``ForceGrassWorlds`` de GCH (le saca ``No Grass`` al mundo). Vacío si GCH no participa.
        apagados: ``ForceNoGrassWorlds`` de GCH (se lo pone). Vacío si GCH no participa.
        salteados: ``Skip-pregenerate-world-spaces`` del ``GrassControl.ini`` efectivo.
    """
    con_flag = {ws.form_id.upper() for ws in informe.no_grass_worldspaces}
    por_forzado, por_apagado, por_salteado = (
        {nombre.lower() for nombre in lista} for lista in (forzados, apagados, salteados)
    )
    mundos: list[str] = []
    destinos: dict[str, list[str]] = {"plugin": [], "gch": [], "ngio": []}
    vistos: set[str] = set()

    def _anotar(editor_id: str, *, flag: bool) -> None:
        if not editor_id or editor_id in vistos:
            return
        vistos.add(editor_id)
        clave = editor_id.lower()
        if clave in por_apagado:
            destinos["gch"].append(editor_id)
        elif flag and clave not in por_forzado:
            destinos["plugin"].append(editor_id)
        elif clave in por_salteado:
            destinos["ngio"].append(editor_id)
        else:
            mundos.append(editor_id)

    for ws in informe.worldspaces:
        if ws.form_id.upper() not in con_flag:
            _anotar(ws.editor_id, flag=False)
    for ws in informe.no_grass_worldspaces:
        _anotar(ws.editor_id, flag=True)
    return AlcanceDeGeneracion(
        mundos=tuple(mundos),
        sin_pasto_por_plugin=tuple(destinos["plugin"]),
        sin_pasto_por_gch=tuple(destinos["gch"]),
        salteados_por_ngio=tuple(destinos["ngio"]),
    )


@dataclass(frozen=True)
class ZeroBoundGrass:
    """Un record GRAS cuya versión ganadora tiene bounds nulos o ausentes."""

    form_id: str
    editor_id: str
    winner_plugin: str  # la version con los bounds rotos: la que carga el juego
    origin_plugin: str  # el master que introdujo el record originalmente (contexto; NO asumir que es el culpable)
    reason: str  # "zeros" | "missing"


@dataclass
class ZeroBoundReport:
    """Reporte del scan de GRAS con Object Bounds inválidos."""

    findings: list[ZeroBoundGrass]
    summary: dict[str, int]

    @property
    def has_findings(self) -> bool:
        """Hay pastos con bounds nulos. Es un aviso, NO un bloqueo.

        El Skyrim original trae ocho (seis en ``Update.esm`` y dos en ``Dragonborn.esm``) y NGIO los coloca igual:
        en un caché real de NGIO 2.3.1, ``SnowGrass01Light`` (000F17FD) aparece en 105 de 315 ``.cgid``.
        """
        return bool(self.findings)

    def to_dict(self) -> dict[str, Any]:
        """Serialización para GUI/LLM (JSON-safe)."""
        return {
            "findings": [
                {
                    "form_id": f.form_id,
                    "editor_id": f.editor_id,
                    "winner_plugin": f.winner_plugin,
                    "origin_plugin": f.origin_plugin,
                    "reason": f.reason,
                }
                for f in self.findings
            ],
            "summary": dict(self.summary),
        }


# ---------------------------------------------------------------------------
# Parsers puros
# ---------------------------------------------------------------------------


def _clean_lines(stdout: str) -> list[str]:
    """Líneas normalizadas: strip + prefijo ``[HH:MM]``/``[HH:MM:SS]`` removido."""
    return [_TIMESTAMP_PREFIX_RE.sub("", line.strip()) for line in stdout.splitlines()]


def _parse_four_field_worldspace_lines(stdout: str, prefix: str) -> list[GrassWorldspace]:
    """Parsea líneas de 4 campos exactos ``<PREFIX>FormID|EditorID|Plugin``."""
    etiqueta = prefix.rstrip("|")
    resultado: list[GrassWorldspace] = []
    for line in _clean_lines(stdout):
        if not line.startswith(prefix):
            continue
        partes = line.split("|")
        if len(partes) != 4:
            logger.warning("Línea %s malformada (%d campos, esperados 4): %r", etiqueta, len(partes), line)
            continue
        _, form_id, editor_id, plugin = partes
        if not _FORMID_RE.match(form_id):
            logger.warning("Línea %s con FormID inválido: %r", etiqueta, line)
            continue
        resultado.append(GrassWorldspace(form_id=form_id, editor_id=editor_id, plugin=plugin))
    return resultado


def parse_worldspace_lines(stdout: str) -> list[GrassWorldspace]:
    """Parsea las líneas ``WSGRASS|FormID|EditorID|Plugin`` del script.

    Conteo de campos EXACTO (4): campos de más = corrupción, de menos =
    truncado — ambas se saltean con warning (review #259). El FormID inválido
    también. ``'|'`` es inválido en filenames de Windows, así que el split es
    seguro para plugins y EditorIDs.
    """
    return _parse_four_field_worldspace_lines(stdout, WSGRASS_PREFIX)


def parse_no_grass_worldspace_lines(stdout: str) -> list[GrassWorldspace]:
    """Parsea las líneas ``WSNOGRASS|FormID|EditorID|Plugin`` del script (4 campos exactos)."""
    return _parse_four_field_worldspace_lines(stdout, WSNOGRASS_PREFIX)


def parse_zero_bound_lines(stdout: str) -> list[ZeroBoundGrass]:
    """Parsea las líneas ``ZEROBOUND|FormID|EditorID|Winner|Source|reason``."""
    resultado: list[ZeroBoundGrass] = []
    for line in _clean_lines(stdout):
        if not line.startswith(ZEROBOUND_PREFIX):
            continue
        partes = line.split("|")
        if len(partes) != 6:
            logger.warning("Línea ZEROBOUND malformada (%d campos, esperados 6): %r", len(partes), line)
            continue
        _, form_id, editor_id, winner, origin, reason = partes
        if not _FORMID_RE.match(form_id):
            logger.warning("Línea ZEROBOUND con FormID inválido: %r", line)
            continue
        if reason not in _ZERO_BOUND_REASONS:
            logger.warning("Línea ZEROBOUND con reason desconocido %r: %r", reason, line)
            continue
        resultado.append(
            ZeroBoundGrass(
                form_id=form_id,
                editor_id=editor_id,
                winner_plugin=winner,
                origin_plugin=origin,
                reason=reason,
            )
        )
    return resultado


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------


class GrassAnalyzer:
    """Corre los scripts de diagnóstico de grass y devuelve reportes tipados."""

    async def list_grass_worldspaces(
        self,
        plugins: list[str],
        xedit_runner: GrassXEditRunnerProtocol,
        *,
        timeout: int | None = None,
    ) -> GrassWorldspaceReport:
        """Detecta los worldspaces con pasto del load order.

        Args:
            plugins: Plugins a cargar en xEdit.
            xedit_runner: Runner configurado (se stagea el script primero).
            timeout: Timeout por llamada en segundos (el scan de LAND excede
                los 120s default del runner en load orders reales).

        Returns:
            :class:`GrassWorldspaceReport` con ``editor_ids`` listo para
            ``OnlyPregenerateWorldSpaces``.

        Raises:
            RuntimeError: xEdit falló, la salida está truncada (sin SUMMARY),
                el conteo no cierra (fail-closed — lección #226), o
                ``land_scanned=0`` (el idiom LAND→WRLD no visitó ningún
                record: Skyrim.esm siempre trae LAND, así que un scan real
                jamás da cero — reportarlo como "sin worldspaces" vaciaría
                ``OnlyPregenerateWorldSpaces`` en silencio).
        """
        result = await self._run(SCRIPT_WORLDSPACES, plugins, xedit_runner, timeout)
        worldspaces = parse_worldspace_lines(result.raw_stdout)
        no_grass_worldspaces = parse_no_grass_worldspace_lines(result.raw_stdout)
        summary = self._require_consistent_summary(
            result.raw_stdout,
            key="grass_worldspaces",
            parsed_count=len(worldspaces),
            script=SCRIPT_WORLDSPACES,
        )
        if "no_grass_worldspaces" in summary:
            if summary["no_grass_worldspaces"] != len(no_grass_worldspaces):
                raise RuntimeError(
                    f"Salida de {SCRIPT_WORLDSPACES} inconsistente: SUMMARY declara "
                    f"no_grass_worldspaces={summary['no_grass_worldspaces']}, pero se parsearon "
                    f"{len(no_grass_worldspaces)} líneas WSNOGRASS."
                )
        elif no_grass_worldspaces:
            raise RuntimeError(
                f"Salida de {SCRIPT_WORLDSPACES} inconsistente: se parsearon "
                f"{len(no_grass_worldspaces)} líneas WSNOGRASS pero falta 'no_grass_worldspaces' en SUMMARY."
            )
        if summary.get("land_scanned", 0) == 0:
            raise RuntimeError(
                f"Salida de {SCRIPT_WORLDSPACES} sospechosa: land_scanned=0 con un load order "
                "cargado indica que el scan de LAND no corrió (script roto), no que no haya pasto."
            )
        return GrassWorldspaceReport(
            worldspaces=worldspaces,
            summary=summary,
            no_grass_worldspaces=no_grass_worldspaces,
        )

    async def detect_zero_bound_grass(
        self,
        plugins: list[str],
        xedit_runner: GrassXEditRunnerProtocol,
        *,
        timeout: int | None = None,
    ) -> ZeroBoundReport:
        """Detecta records GRAS con Object Bounds nulos/ausentes (versión ganadora).

        Cero hallazgos con SUMMARY consistente es ÉXITO (reporte vacío). Los
        hallazgos son informativos (ver :attr:`ZeroBoundReport.has_findings`):
        ni impiden generar ni explican por sí solos un caché vacío.

        Si alguien los quiere corregir (Recalc Bounds en Creation Kit), el
        plugin es ``winner_plugin`` (la versión que carga el juego) y NUNCA
        ``origin_plugin``: un override tardío puede romper un record cuyo
        master original tenía bounds válidos.
        """
        result = await self._run(SCRIPT_ZERO_BOUNDS, plugins, xedit_runner, timeout)
        findings = parse_zero_bound_lines(result.raw_stdout)
        summary = self._require_consistent_summary(
            result.raw_stdout,
            key="zero_bounds",
            parsed_count=len(findings),
            script=SCRIPT_ZERO_BOUNDS,
        )
        return ZeroBoundReport(findings=findings, summary=summary)

    @staticmethod
    async def _run(
        script: str,
        plugins: list[str],
        xedit_runner: GrassXEditRunnerProtocol,
        timeout: int | None,
    ) -> XEditResult:
        """Stagea el script, lo corre y aplica el guard fail-closed de #226."""
        await xedit_runner.ensure_scripts_staged([script])
        result = await xedit_runner.run_script(script, plugins, timeout=timeout)
        if not result.success:
            detalle = "; ".join(result.errors) or result.raw_stderr.strip() or f"exit code {result.return_code}"
            raise RuntimeError(f"El análisis de xEdit falló ({detalle}).")
        return result

    @staticmethod
    def _require_consistent_summary(
        stdout: str,
        *,
        key: str,
        parsed_count: int,
        script: str,
    ) -> dict[str, int]:
        """SUMMARY presente y con conteo que cierra, o RuntimeError.

        El SUMMARY se busca sobre las líneas normalizadas (mismo strip de
        timestamp que los parsers) para no depender del build de xEdit.
        """
        summary = parse_summary_line("\n".join(_clean_lines(stdout)))
        if key not in summary:
            raise RuntimeError(f"Salida de {script} truncada: falta la línea SUMMARY (el script no llegó a Finalize).")
        if summary[key] != parsed_count:
            raise RuntimeError(
                f"Salida de {script} inconsistente: SUMMARY declara {key}={summary[key]} "
                f"pero se parsearon {parsed_count} líneas (stdout corrupto o entrelazado)."
            )
        return summary


__all__ = [
    "SCRIPT_WORLDSPACES",
    "SCRIPT_ZERO_BOUNDS",
    "WSGRASS_PREFIX",
    "ZEROBOUND_PREFIX",
    "AlcanceDeGeneracion",
    "GrassAnalyzer",
    "GrassWorldspace",
    "GrassWorldspaceReport",
    "ZeroBoundGrass",
    "ZeroBoundReport",
    "calcular_alcance",
    "parse_worldspace_lines",
    "parse_zero_bound_lines",
]
