"""Guard de etapas previas de la etapa 9 (SOP §1 / §5 regla 2) para caminos nuevos de LODs.

**La regla.** ``sky_claw/local/AGENTS.md`` §5.2: *ningún camino nuevo puede
invocar DynDOLOD antes de que Wrye Bash + Synthesis estén completos, y todo
camino nuevo de invocación de LODs DEBE agregar un guard de runtime*. La tabla de
dependencias de §1 exige además la etapa 8 (grass precache). El camino de la GUI
(``GenerateLodsStrategy``) arrastra esa deuda documentada; el camino REMOTO
(#661, tool del agente) es nuevo y nace con el guard.

**Qué prueba y qué no, dicho como propiedad.** Prueba que los ARTEFACTOS de las
etapas 6, 7 y 8 existen y están activos en el perfil MO2 que la etapa 9 va a
leer:

* etapa 6 — el artefacto ``BASHED_PATCH_NAME`` habilitado en el ``plugins.txt`` del perfil;
* etapa 7 — ``Synthesis.esp`` habilitado en el mismo ``plugins.txt``;
* etapa 8 — al menos un ``.cgid`` NORMAL real (no solo estacional) bajo ``grass/``,
  con cualquier grafía, en el ``overwrite`` de MO2 o en un mod habilitado del ``modlist.txt``
  (lector único: ``sky_claw.local.mo2.grass_overlay``).

**No** prueba que se hayan regenerado DESPUÉS del último cambio de load order:
eso exige un registro de corridas por etapa que el repo no tiene. Un artefacto
viejo pasa el guard; un pipeline que nunca corrió esas etapas, no.

**Fail-closed.** Sin perfil MO2 (standalone), con un ``plugins.txt`` ilegible o
un ``modlist.txt`` malformado, la etapa se declara faltante: "no lo pude leer"
nunca es "está".
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import pathlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from sky_claw.local.mo2.grass_overlay import hay_cache_de_pasto_visible
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes
from sky_claw.local.tools import stage_readiness
from sky_claw.local.tools.patcher_pipeline import PatcherPipeline, PatcherPipelineError
from sky_claw.local.tools.stage_readiness import (
    OUTPUTS_MODS_POSTERIORES,
    OUTPUTS_PLUGINS_POSTERIORES,
    StageReadinessState,
)
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

logger = logging.getLogger(__name__)

#: Base histórica. El nombre real es el del GRUPO de Synthesis (V2) y puede
#: tener splits ``_2.._N`` (Mutagen `KeyForIndex`), así que el caller pasa la
#: lista efectiva; esta constante queda sólo como default retrocompatible.
PLUGIN_DE_WRYE_BASH = BASHED_PATCH_NAME
PLUGIN_DE_SYNTHESIS = "Synthesis.esp"

#: Claves del mapa tipado ``EvidenciaDeEtapasPrevias.estados``. ``texgen`` es la
#: dependencia de una corrida PARCIAL (``run_texgen=False`` ⇒ ``NOT_APPLICABLE``).
DEPENDENCIA_ETAPA_6 = "6"
DEPENDENCIA_ETAPA_7 = "7"
DEPENDENCIA_ETAPA_8 = "8"
DEPENDENCIA_TEXGEN = "texgen"
DEPENDENCIAS_ETAPA_9 = (DEPENDENCIA_ETAPA_6, DEPENDENCIA_ETAPA_7, DEPENDENCIA_ETAPA_8)
_ESTADOS_BLOQUEANTES = frozenset({StageReadinessState.MISSING, StageReadinessState.STALE})
#: Marcadores de un motivo que indica evidencia DESACTUALIZADA o no verificable,
#: no simplemente ausente. Se usan al reconstruir el mapa tipado desde la tupla
#: legada de ``faltantes`` (review P0-C): perder ``STALE`` degradaba el dictamen.
_MARCADORES_DE_STALE = (
    "STALE",
    "sin load order",
    "configuración V2",
    "contiguos",
    "ordenados",
    "orden de grupos",
)


@dataclass(frozen=True, slots=True)
class EvidenciaDeEtapasPrevias:
    """Evidencia de las etapas 6–8: ``faltantes`` legado + mapa tipado por dependencia.

    ``estados`` es ``dependencia → StageReadinessState``. Se conserva
    ``.faltantes`` (y por tanto ``.completas()``) sin cambios para no romper
    ninguno de los guards ni los canales HITL. Un estado ``MISSING``/``STALE``
    aparece en ``dependencias_bloqueantes()``; ``NOT_APPLICABLE`` (corrida
    parcial) y ``SKIPPED_EXPLICIT`` (override aprobado) no bloquean.
    """

    faltantes: tuple[str, ...]
    estados: Mapping[str, StageReadinessState] = field(default_factory=lambda: MappingProxyType({}))

    def completas(self) -> bool:
        return not self.faltantes

    def estado_de(self, dependencia: str) -> StageReadinessState:
        return self.estados.get(dependencia, StageReadinessState.MISSING)

    def dependencias_bloqueantes(self) -> tuple[str, ...]:
        return tuple(sorted(dep for dep, estado in self.estados.items() if estado in _ESTADOS_BLOQUEANTES))


def marcar_corrida_parcial(evidencia: EvidenciaDeEtapasPrevias, *, run_texgen: bool) -> EvidenciaDeEtapasPrevias:
    """``run_texgen=False`` ⇒ la dependencia de TexGen es ``NOT_APPLICABLE``."""
    if run_texgen:
        return evidencia
    estados = dict(evidencia.estados)
    estados[DEPENDENCIA_TEXGEN] = StageReadinessState.NOT_APPLICABLE
    return dataclasses.replace(evidencia, estados=MappingProxyType(estados))


def marcar_override_hitl(evidencia: EvidenciaDeEtapasPrevias, *, interaction_mode: str) -> EvidenciaDeEtapasPrevias:
    """Override HITL aprobado: asistido/remoto ⇒ ``SKIPPED_EXPLICIT``; desatendido NUNCA.

    El dispatcher desatendido no tiene canal humano (SOP §5.2, #661). Un
    intento de marcarlo se registra y deja la evidencia intacta (fail-closed).
    """
    if interaction_mode not in ("asistido", "remoto"):
        logger.warning(
            "override HITL de etapas previas rechazado en modo %r: jamás en desatendido",
            interaction_mode,
            extra={"pipeline_stage": 9, "tx_id": None},
        )
        return evidencia
    estados = {
        dep: (StageReadinessState.SKIPPED_EXPLICIT if estado in _ESTADOS_BLOQUEANTES else estado)
        for dep, estado in evidencia.estados.items()
    }
    return dataclasses.replace(evidencia, estados=MappingProxyType(estados))


def evidencia_tipada_de_faltantes(
    faltantes: Sequence[str],
    *,
    run_texgen: bool = True,
    override_hitl: bool = False,
    interaction_mode: str = "desatendido",
) -> EvidenciaDeEtapasPrevias:
    """Reconstruye el mapa tipado desde los ``faltantes`` de un guard ya corrido.

    Las superficies de la etapa 9 (dispatcher y tool remota) reciben una TUPLA
    de motivos de ``etapas_previas_faltantes``; con esta primitiva pueden
    declarar el estado de cada dependencia sin verificar dos veces. Los motivos
    de frescura/consistencia (``STALE``, ``sin load order``, V2, splits) conservan
    ``STALE``; el resto de los motivos se declara ``MISSING``. Un override
    aprobado convierte los estados bloqueantes en ``SKIPPED_EXPLICIT`` (jamás
    en desatendido) y ``run_texgen=False`` declara ``NOT_APPLICABLE``.
    """
    estados: dict[str, StageReadinessState] = {}
    atribuidos: set[str] = set()
    for dep in DEPENDENCIAS_ETAPA_9:
        motivos = tuple(
            motivo
            for motivo in faltantes
            if f"etapa {dep}" in motivo or (dep in ("6", "7") and "sin load order" in motivo)
        )
        atribuidos.update(motivos)
        if not motivos:
            estados[dep] = StageReadinessState.COMMITTED_FRESH
        elif any(marcador in motivo for motivo in motivos for marcador in _MARCADORES_DE_STALE):
            estados[dep] = StageReadinessState.STALE
        else:
            estados[dep] = StageReadinessState.MISSING
    if any(motivo not in atribuidos for motivo in faltantes):
        # Un motivo que no nombra ninguna etapa (p.ej. «no se pudieron verificar las
        # etapas previas: …» cuando la verificación lanza) dice que NO se pudo
        # verificar: ninguna dependencia puede quedar ``COMMITTED_FRESH`` (CodeRabbit #1183).
        estados = {
            dep: StageReadinessState.STALE if estado is StageReadinessState.COMMITTED_FRESH else estado
            for dep, estado in estados.items()
        }
    evidencia = EvidenciaDeEtapasPrevias(faltantes=tuple(faltantes), estados=MappingProxyType(estados))
    evidencia = marcar_corrida_parcial(evidencia, run_texgen=run_texgen)
    if override_hitl:
        evidencia = marcar_override_hitl(evidencia, interaction_mode=interaction_mode)
    return evidencia


def _plugins_habilitados_ordenados(plugins_txt: pathlib.Path) -> list[str] | None:
    try:
        lineas = plugins_txt.read_text(encoding="utf-8-sig", errors="strict").splitlines()
    except (OSError, UnicodeError):
        return None
    return [linea[1:].strip() for linea in lineas if linea.startswith("*")]


def _plugins_habilitados(plugins_txt: pathlib.Path) -> set[str] | None:
    ordenados = _plugins_habilitados_ordenados(plugins_txt)
    if ordenados is None:
        return None
    return {p.lower() for p in ordenados}


def descubrir_grupos_de_synthesis(
    *,
    settings_path: pathlib.Path | None = None,
    profile_identifier: str | None = None,
    usar_cwd: bool = True,
) -> tuple[str, ...] | None:
    """Grupos habilitados del perfil de Synthesis configurado (fuente única de la resolución).

    ``None``: no hay ``PipelineSettings.json`` (entorno legado sin V2). ``()``: hay settings
    pero son inválidos o el perfil no se puede verificar (el llamador falla cerrado). Si no,
    los nombres de grupo en orden de definición. Misma precedencia que
    ``SynthesisPipelineService._ensure_synthesis_runner``: ``SYNTHESIS_PIPELINE_SETTINGS`` y
    ``SYNTHESIS_PROFILE_IDENTIFIER`` mandan sobre el perfil de MO2.
    """
    ruta_settings = settings_path
    if ruta_settings is None:
        env_settings = os.environ.get("SYNTHESIS_PIPELINE_SETTINGS")
        if env_settings:
            ruta_settings = pathlib.Path(env_settings)
        elif usar_cwd:
            # Camino LEGADO por compatibilidad. La etapa 9 tipada y los guards de
            # frescura llaman con ``usar_cwd=False``: el descubrimiento no puede
            # depender del directorio de trabajo del proceso (P0-C).
            default_path = pathlib.Path.cwd() / "PipelineSettings.json"
            if default_path.is_file():
                ruta_settings = default_path

    if ruta_settings is None or not ruta_settings.is_file():
        return None

    # Precedencia idéntica a SynthesisPipelineService._ensure_synthesis_runner:
    # SYNTHESIS_PROFILE_IDENTIFIER tiene prioridad sobre el perfil MO2.
    synthesis_profile_id = os.environ.get("SYNTHESIS_PROFILE_IDENTIFIER") or (
        profile_identifier.strip() if isinstance(profile_identifier, str) and profile_identifier.strip() else None
    )

    resolved_profile_id = synthesis_profile_id
    if resolved_profile_id is None:
        try:
            raw = json.loads(ruta_settings.read_text(encoding="utf-8-sig"))
            profiles = raw.get("Profiles", []) if isinstance(raw, dict) else []
            for p in profiles:
                if isinstance(p, dict) and p.get("Nickname") == "Default":
                    resolved_profile_id = "Default"
                    break
            if resolved_profile_id is None and len(profiles) == 1 and isinstance(profiles[0], dict):
                nick = profiles[0].get("Nickname")
                p_id = profiles[0].get("ID")
                resolved_profile_id = nick or p_id
        except (OSError, UnicodeError, json.JSONDecodeError):
            return ()

    if not resolved_profile_id:
        return ()

    try:
        settings_profile = PatcherPipeline.inspect_synthesis_settings(
            settings_path=ruta_settings,
            profile_identifier=resolved_profile_id,
        )
    except PatcherPipelineError:
        return ()
    return tuple(settings_profile.group_names)


def descubrir_plugins_de_synthesis(
    *,
    settings_path: pathlib.Path | None = None,
    profile_identifier: str | None = None,
    carpetas_de_salida: Sequence[pathlib.Path] = (),
    usar_cwd: bool = True,
) -> tuple[str, ...]:
    """Descubre los plugins ESP esperados de Synthesis según PipelineSettings.json y splits en disco.

    SOP §2.7: cada grupo habilitado en el perfil activo genera ``<Grupo>.esp``.
    Si además se generaron splits ``_2.._N`` (Mutagen MultiModFileSplitter) en
    alguna de las carpetas de salida (p. ej. overwrite/ o mods/Synthesis Output),
    también deben estar habilitados.
    Si no hay settings en el sistema, retorna (PLUGIN_DE_SYNTHESIS,).
    Si hay settings pero son inválidos o no se puede verificar el perfil, retorna ()
    para que el guard falle cerrado y no valide con un ESP ajeno.
    """
    grupos = descubrir_grupos_de_synthesis(
        settings_path=settings_path, profile_identifier=profile_identifier, usar_cwd=usar_cwd
    )
    # Si NO existe archivo de settings (entorno legacy/standalone sin V2),
    # se conserva el default histórico estricto de un único Synthesis.esp.
    if grupos is None:
        return (PLUGIN_DE_SYNTHESIS,)
    group_names = list(grupos)
    if not group_names:
        return ()

    # Conservar orden de definición de grupos y orden numérico de splits
    plugins_ordenados: list[str] = []
    for gname in group_names:
        plugins_ordenados.append(f"{gname}.esp")
        splits_del_grupo: list[tuple[int, str]] = []
        for carpeta in carpetas_de_salida:
            if not carpeta.is_dir():
                continue
            try:
                with os.scandir(carpeta) as entradas:
                    for entrada in entradas:
                        if not entrada.is_file(follow_symlinks=False):
                            continue
                        fname = entrada.name
                        if not fname.lower().endswith(".esp"):
                            continue
                        patron = re.compile(rf"^{re.escape(gname)}_(?:[2-9]|[1-9][0-9]+)\.esp$", re.IGNORECASE)
                        if patron.fullmatch(fname):
                            split_num = int(fname[len(gname) + 1 : -4])
                            splits_del_grupo.append((split_num, fname))
            except OSError:
                continue
        splits_vistos: set[int] = set()
        for split_num, fname in sorted(splits_del_grupo, key=lambda s: s[0]):
            if split_num not in splits_vistos:
                splits_vistos.add(split_num)
                plugins_ordenados.append(fname)

    return tuple(plugins_ordenados)


def verificar_etapas_previas_de_lods(
    *,
    plugins_txt: pathlib.Path | None,
    modlist_txt: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    overwrite_dir: pathlib.Path | None,
    plugins_de_synthesis: Sequence[str] | None = None,
    perfil: pathlib.Path | None = None,
    game: pathlib.Path | None = None,
    mo2: pathlib.Path | None = None,
    almacen: object | None = None,
) -> EvidenciaDeEtapasPrevias:
    """Verifica los ARTEFACTOS de las etapas 6, 7 y 8 y devuelve estados tipados.

    Con ``perfil``/``game``/``mo2`` disponibles, la etapa 6 deja de conformarse
    con ver ``BASHED_PATCH_NAME`` habilitado en ``plugins.txt``: delega en
    :func:`stage_readiness.evaluar_etapa6` (recibo CAS, huella con los outputs
    de las etapas 7/8/9 explícitamente excluidos y SHA-256 del parche ganador).
    La etapa 8 usa los BYTES CAPTURADOS del ``modlist.txt`` —interpretados por
    ``parsear_modlist_bytes``— para que el overlay no relea el disco después de
    ``capturar_perfil`` (cero TOCTOU). Sin esas raíces se conserva íntegro el
    contrato legado por ruta, fail-closed.
    """
    faltantes: list[str] = []
    estados: dict[str, StageReadinessState] = {}
    lista_habilitados = _plugins_habilitados_ordenados(plugins_txt) if plugins_txt is not None else None
    estado6_legado = StageReadinessState.MISSING
    if lista_habilitados is None:
        faltantes.append(
            "no se pudo leer el plugins.txt del perfil MO2 activo: sin load order no hay forma de probar "
            "las etapas 6 (Wrye Bash) y 7 (Synthesis)"
        )
        estado6_legado = StageReadinessState.STALE
        estados[DEPENDENCIA_ETAPA_7] = StageReadinessState.STALE
    else:
        habilitados_set = {p.casefold() for p in lista_habilitados}
        if PLUGIN_DE_WRYE_BASH.casefold() not in habilitados_set:
            faltantes.append(f"etapa 6 (Wrye Bash): '{PLUGIN_DE_WRYE_BASH}' no está habilitado en el perfil")
            estado6_legado = StageReadinessState.MISSING
        else:
            estado6_legado = StageReadinessState.COMMITTED_FRESH

        inicio_etapa7 = len(faltantes)
        esperados_synthesis: tuple[str, ...]
        if plugins_de_synthesis is None:
            esperados_synthesis = (PLUGIN_DE_SYNTHESIS,)
            ausentes_synthesis = [p for p in esperados_synthesis if p.casefold() not in habilitados_set]
        elif not plugins_de_synthesis:
            # H1: Configuración V2 no verificable o perfil no encontrado
            faltantes.append(
                "etapa 7 (Synthesis): configuración V2 no verificable o perfil no encontrado en PipelineSettings.json"
            )
            esperados_synthesis = ()
            ausentes_synthesis = []
        else:
            esperados_synthesis = tuple(plugins_de_synthesis)
            ausentes_synthesis = [p for p in esperados_synthesis if p.casefold() not in habilitados_set]

        if ausentes_synthesis:
            if len(ausentes_synthesis) == 1 and plugins_de_synthesis is None:
                faltantes.append(f"etapa 7 (Synthesis): '{PLUGIN_DE_SYNTHESIS}' no está habilitado en el perfil")
            else:
                faltantes.append(
                    f"etapa 7 (Synthesis): no está(n) habilitado(s) en el perfil: {', '.join(ausentes_synthesis)}"
                )
        elif esperados_synthesis and lista_habilitados:
            # H-02: Validar contigüidad de splits y orden de grupos en plugins.txt
            posiciones_por_plugin = {p.casefold(): idx for idx, p in enumerate(lista_habilitados)}
            mapa_grupos: dict[str, list[str]] = {}
            for p in esperados_synthesis:
                stem = pathlib.Path(p).stem
                partes = stem.rsplit("_", 1)
                g_base = partes[0] if len(partes) == 2 and partes[1].isdigit() and int(partes[1]) >= 2 else stem
                mapa_grupos.setdefault(g_base, []).append(p)

            ultimas_posiciones_grupos: list[tuple[str, int, int]] = []

            for g_base, g_plugins in mapa_grupos.items():
                activos_del_grupo = [p for p in g_plugins if p.casefold() in posiciones_por_plugin]
                if not activos_del_grupo:
                    continue
                posiciones = [posiciones_por_plugin[p.casefold()] for p in activos_del_grupo]

                min_p = min(posiciones)
                max_p = max(posiciones)
                if max_p - min_p + 1 != len(posiciones):
                    faltantes.append(f"etapa 7 (Synthesis): los splits de '{g_base}' no son contiguos en plugins.txt")

                pos_prev = -1
                for p in activos_del_grupo:
                    pos = posiciones_por_plugin[p.casefold()]
                    if pos < pos_prev:
                        faltantes.append(
                            f"etapa 7 (Synthesis): los splits de '{g_base}' no están ordenados ascendentemente en plugins.txt"
                        )
                        break
                    pos_prev = pos

                ultimas_posiciones_grupos.append((g_base, min_p, max_p))

            for i in range(len(ultimas_posiciones_grupos)):
                for j in range(i + 1, len(ultimas_posiciones_grupos)):
                    g_i, _, max_i = ultimas_posiciones_grupos[i]
                    g_j, min_j, _ = ultimas_posiciones_grupos[j]
                    if min_j < max_i:
                        faltantes.append(
                            f"etapa 7 (Synthesis): orden de grupos invertido en plugins.txt: "
                            f"'{g_j}' aparece antes que '{g_i}'"
                        )
        motivos7 = faltantes[inicio_etapa7:]
        if not motivos7:
            estados[DEPENDENCIA_ETAPA_7] = StageReadinessState.COMMITTED_FRESH
        elif any(
            "configuración V2" in m or "contiguos" in m or "ordenados" in m or "orden de grupos" in m for m in motivos7
        ):
            estados[DEPENDENCIA_ETAPA_7] = StageReadinessState.STALE
        else:
            estados[DEPENDENCIA_ETAPA_7] = StageReadinessState.MISSING

    # --- Captura ÚNICA del perfil (cuando el caller aporta las raíces) -------
    raices_disponibles = all(isinstance(valor, pathlib.Path) for valor in (perfil, game, mo2))
    captura: dict[str, bytes | None] | None = None
    fallo_captura = False
    if raices_disponibles:
        assert isinstance(perfil, pathlib.Path)
        try:
            captura = stage_readiness.capturar_perfil(perfil)
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            logger.warning(
                "etapa 9 STALE: no se pudo capturar el perfil activo: %s",
                exc,
                extra={"pipeline_stage": 9, "tx_id": None},
            )
            fallo_captura = True

    # --- Etapa 6: recibo CAS + huella filtrando outputs 7/8/9 + SHA-256 ----
    if fallo_captura:
        # Con raíces disponibles NO se cae al camino legado: una captura
        # fallida nunca puede acreditar frescura por plugins.txt.
        estados[DEPENDENCIA_ETAPA_6] = StageReadinessState.STALE
        if not any("etapa 6" in motivo for motivo in faltantes):
            faltantes.append(
                "etapa 6 (Wrye Bash): STALE — no se pudo capturar el perfil para verificar "
                "el recibo, la huella y el SHA-256 del ganador"
            )
    elif captura is not None:
        from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto

        # ``captura`` sólo existe cuando las TRES raíces son Path; el assert
        # estrecha el tipo para ``evaluar_etapa6`` sin inventar un fallback.
        assert isinstance(perfil, pathlib.Path)
        assert isinstance(game, pathlib.Path)
        assert isinstance(mo2, pathlib.Path)
        salidas_plugins = tuple(
            dict.fromkeys((*(plugins_de_synthesis or (PLUGIN_DE_SYNTHESIS,)), *OUTPUTS_PLUGINS_POSTERIORES))
        )
        estado6 = stage_readiness.evaluar_etapa6(
            perfil=perfil,
            game=game,
            mo2=mo2,
            mods_dir=mods_dir,
            outputs_plugins=salidas_plugins,
            outputs_mods=OUTPUTS_MODS_POSTERIORES,
            almacen=almacen if almacen is not None else almacen_por_defecto(),
        )
        estados[DEPENDENCIA_ETAPA_6] = estado6
        if estado6 is not StageReadinessState.COMMITTED_FRESH and not any("etapa 6" in motivo for motivo in faltantes):
            faltantes.append(
                f"etapa 6 (Wrye Bash): {estado6.value} — el recibo, la huella o el SHA-256 del ganador "
                "no acreditan frescura para la etapa 9"
            )
    else:
        estados[DEPENDENCIA_ETAPA_6] = estado6_legado

    # --- Etapa 8: overlay real, pero con los BYTES de la captura ------------
    if fallo_captura:
        estados[DEPENDENCIA_ETAPA_8] = StageReadinessState.STALE
        faltantes.append(
            "etapa 8 (No Grass In Objects): STALE — no se pudo capturar el modlist.txt "
            "para verificar el overlay de grass"
        )
    else:
        kwargs_captura: dict[str, bytes | None] = {}
        modlist_invalida = False
        if captura is not None:
            datos_modlist = captura["modlist.txt"]
            if isinstance(datos_modlist, bytes):
                try:
                    parsear_modlist_bytes(datos_modlist)
                except VfsAttestationError as exc:
                    logger.warning(
                        "etapa 9 STALE: modlist capturada inválida: %s",
                        exc,
                        extra={"pipeline_stage": 9, "tx_id": None},
                    )
                    modlist_invalida = True
                    estados[DEPENDENCIA_ETAPA_8] = StageReadinessState.STALE
                    faltantes.append(
                        "etapa 8 (No Grass In Objects): STALE — la captura de modlist.txt no es "
                        "verificable; el overlay de grass no puede darse por bueno"
                    )
                kwargs_captura["modlist_bytes"] = datos_modlist
            else:
                # Ausencia PROBADA: None NO debe caer en el fallback por ruta.
                kwargs_captura["modlist_bytes"] = None

        if not modlist_invalida and not hay_cache_de_pasto_visible(
            modlist_txt=modlist_txt,
            mods_dir=mods_dir,
            overwrite_dir=overwrite_dir,
            **kwargs_captura,
        ):
            faltantes.append(
                "etapa 8 (No Grass In Objects): no hay cache de grass normal visible en overwrite/Grass ni en un "
                "mod habilitado (se exige un *.cgid con nombre de celda, no vacío y ganador del overlay; las "
                "cachés estacionales .WIN/.SPR/.SUM/.AUT.cgid no cuentan)"
            )
            estados.setdefault(DEPENDENCIA_ETAPA_8, StageReadinessState.MISSING)
        elif not modlist_invalida:
            estados.setdefault(DEPENDENCIA_ETAPA_8, StageReadinessState.COMMITTED_FRESH)

    return EvidenciaDeEtapasPrevias(faltantes=tuple(faltantes), estados=MappingProxyType(estados))


async def etapas_previas_faltantes(verificar: Callable[[], EvidenciaDeEtapasPrevias]) -> tuple[str, ...]:
    """Corre ``verificar`` (I/O de disco) fuera del loop y devuelve las etapas que faltan.

    Es la ÚNICA puerta de las superficies que lanzan la etapa 9 sin un humano en la
    PC (tool del agente y dispatcher en modo desatendido): las dos comparten así el
    mismo fail-closed. Un error al verificar es una etapa faltante, nunca "está".
    """
    try:
        evidencia = await asyncio.to_thread(verificar)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- el guard no puede abrirse por un error de lectura
        logger.warning("no se pudieron verificar las etapas previas de la etapa 9", exc_info=True)
        return (f"no se pudieron verificar las etapas previas: {exc}",)
    return tuple(evidencia.faltantes)
