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
* etapa 7 — con el perfil real, ESP de Synthesis habilitados, ganadores y con masters disponibles;
* etapa 8 — al menos un ``.cgid`` NORMAL real (no solo estacional) bajo ``grass/``,
  con cualquier grafía, en el ``overwrite`` de MO2 o en un mod habilitado del ``modlist.txt``
  (lector único: ``sky_claw.local.mo2.grass_overlay``).

Se cotejan los recibos del Bashed Patch y de cada grupo administrado de Synthesis.
Una salida externa histórica sin recibo sólo acredita visibilidad, orden y masters.
La antigüedad de la caché de pasto queda fuera de esta comprobación.

**Fail-closed.** Sin perfil MO2 (standalone), con un ``plugins.txt`` ilegible o
un ``modlist.txt`` malformado, la etapa se declara faltante: "no lo pude leer"
nunca es "está".

**Motivos tipados (P1-C).** Cada faltante es un :class:`MotivoDeEtapaPrevia` con un
:class:`CodigoDeMotivo`, las dependencias que nombra y su estado; la tabla
:data:`CLASIFICACION_DE_MOTIVOS` fija qué dependencias y estados admite cada código. El
estado publicado de una dependencia se DERIVA de los motivos que la nombran
(:func:`evidencia_desde_motivos`); el texto en español es presentación y cambiarlo no
reclasifica nada. Las superficies reciben la evidencia entera por la compuerta única
:func:`evidencia_de_etapas_previas` y publican con :func:`estados_para_publicar`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import json
import logging
import os
import pathlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from sky_claw.local.loot.outcome import parse_load_order_bytes
from sky_claw.local.mo2.grass_overlay import hay_cache_de_pasto_visible
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes
from sky_claw.local.tools import stage_readiness
from sky_claw.local.tools.patcher_pipeline import PatcherPipeline, PatcherPipelineError
from sky_claw.local.tools.stage_readiness import (
    OUTPUTS_MODS_POSTERIORES,
    OUTPUTS_PLUGINS_POSTERIORES,
    StageReadinessState,
)
from sky_claw.local.tools.synthesis_activacion import DiffDeActivacionError, agrupar_salidas, calcular_diff_de_captura
from sky_claw.local.tools.synthesis_configuracion import PerfilDeSynthesis
from sky_claw.local.tools.synthesis_runner import SynthesisValidationError
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME
from sky_claw.local.validators.synthesis_perfil import verificar_synthesis_activa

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


class CodigoDeMotivo(enum.StrEnum):
    """Por qué una dependencia de la etapa 9 no está acreditada. El estado sale de acá, no del texto."""

    PLUGINS_TXT_ILEGIBLE = "PLUGINS_TXT_ILEGIBLE"
    CAPTURA_DE_PERFIL_FALLIDA = "CAPTURA_DE_PERFIL_FALLIDA"
    BASHED_PATCH_NO_HABILITADO = "BASHED_PATCH_NO_HABILITADO"
    ETAPA6_SIN_FRESCURA = "ETAPA6_SIN_FRESCURA"
    SYNTHESIS_NO_HABILITADO = "SYNTHESIS_NO_HABILITADO"
    SYNTHESIS_SALIDA_NO_VERIFICABLE = "SYNTHESIS_SALIDA_NO_VERIFICABLE"
    SYNTHESIS_V2_NO_VERIFICABLE = "SYNTHESIS_V2_NO_VERIFICABLE"
    SPLITS_NO_CONTIGUOS = "SPLITS_NO_CONTIGUOS"
    SPLITS_DESORDENADOS = "SPLITS_DESORDENADOS"
    ORDEN_DE_GRUPOS = "ORDEN_DE_GRUPOS"
    MODLIST_CAPTURADA_INVALIDA = "MODLIST_CAPTURADA_INVALIDA"
    GRASS_CACHE_NO_VISIBLE = "GRASS_CACHE_NO_VISIBLE"
    VERIFICACION_FALLIDA = "VERIFICACION_FALLIDA"
    RAIZ_FALTANTE_ETAPA6 = "RAIZ_FALTANTE_ETAPA6"


@dataclass(frozen=True, slots=True)
class ClasificacionDeMotivo:
    """Dependencias que un código puede nombrar y estados bloqueantes que puede declarar."""

    dependencias: frozenset[str]
    estados: frozenset[StageReadinessState]


def _clase(dependencias: tuple[str, ...], *estados: StageReadinessState) -> ClasificacionDeMotivo:
    return ClasificacionDeMotivo(dependencias=frozenset(dependencias), estados=frozenset(estados))


_MISSING = StageReadinessState.MISSING
_STALE = StageReadinessState.STALE

#: Tabla CERRADA código → clasificación (ancla: ``tests/test_stage9_motivos_estructurados.py``).
#: ``BASHED_PATCH_NO_HABILITADO`` y ``ETAPA6_SIN_FRESCURA`` admiten los dos estados porque con
#: las raíces del perfil el estado lo dicta ``stage_readiness.evaluar_etapa6``.
CLASIFICACION_DE_MOTIVOS: Mapping[CodigoDeMotivo, ClasificacionDeMotivo] = MappingProxyType(
    {
        CodigoDeMotivo.PLUGINS_TXT_ILEGIBLE: _clase((DEPENDENCIA_ETAPA_6, DEPENDENCIA_ETAPA_7), _STALE),
        CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA: _clase(DEPENDENCIAS_ETAPA_9, _STALE),
        CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO: _clase((DEPENDENCIA_ETAPA_6,), _MISSING, _STALE),
        CodigoDeMotivo.ETAPA6_SIN_FRESCURA: _clase((DEPENDENCIA_ETAPA_6,), _MISSING, _STALE),
        CodigoDeMotivo.SYNTHESIS_NO_HABILITADO: _clase((DEPENDENCIA_ETAPA_7,), _MISSING),
        CodigoDeMotivo.SYNTHESIS_SALIDA_NO_VERIFICABLE: _clase((DEPENDENCIA_ETAPA_7,), _MISSING, _STALE),
        CodigoDeMotivo.SYNTHESIS_V2_NO_VERIFICABLE: _clase((DEPENDENCIA_ETAPA_7,), _STALE),
        CodigoDeMotivo.SPLITS_NO_CONTIGUOS: _clase((DEPENDENCIA_ETAPA_7,), _STALE),
        CodigoDeMotivo.SPLITS_DESORDENADOS: _clase((DEPENDENCIA_ETAPA_7,), _STALE),
        CodigoDeMotivo.ORDEN_DE_GRUPOS: _clase((DEPENDENCIA_ETAPA_7,), _STALE),
        CodigoDeMotivo.MODLIST_CAPTURADA_INVALIDA: _clase((DEPENDENCIA_ETAPA_8,), _STALE),
        CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE: _clase((DEPENDENCIA_ETAPA_8,), _MISSING),
        CodigoDeMotivo.VERIFICACION_FALLIDA: _clase(DEPENDENCIAS_ETAPA_9, _STALE),
        CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6: _clase((DEPENDENCIA_ETAPA_6,), _STALE),
    }
)


@dataclass(frozen=True, slots=True)
class MotivoDeEtapaPrevia:
    """Un faltante tipado: código + dependencias que nombra + estado bloqueante + texto para el operador.

    Se valida contra :data:`CLASIFICACION_DE_MOTIVOS` al construirse: un motivo fuera de su
    clasificación es un error de programación y lanza ``ValueError`` (la compuerta lo convierte
    en ``VERIFICACION_FALLIDA``, nunca en «está»).
    """

    codigo: CodigoDeMotivo
    dependencias: tuple[str, ...]
    estado: StageReadinessState
    texto: str

    def __post_init__(self) -> None:
        clase = CLASIFICACION_DE_MOTIVOS.get(self.codigo)
        if clase is None:
            raise ValueError(f"código de motivo sin clasificar: {self.codigo!r}")
        if not self.dependencias or not set(self.dependencias) <= clase.dependencias:
            raise ValueError(f"{self.codigo.value}: dependencias no admitidas {self.dependencias!r}")
        if self.estado not in clase.estados:
            raise ValueError(f"{self.codigo.value}: estado no admitido {self.estado!r}")
        if not isinstance(self.texto, str) or not self.texto:
            raise ValueError(f"{self.codigo.value}: el motivo necesita un texto para el operador")


@dataclass(frozen=True, slots=True)
class EvidenciaDeEtapasPrevias:
    """Evidencia de las etapas 6–8: ``faltantes`` legado + mapa tipado por dependencia.

    ``estados`` es ``dependencia → StageReadinessState``. Se conserva
    ``.faltantes`` (y por tanto ``.completas()``) sin cambios para no romper
    ninguno de los guards ni los canales HITL. Un estado ``MISSING``/``STALE``
    aparece en ``dependencias_bloqueantes()``; ``NOT_APPLICABLE`` (corrida
    parcial) y ``SKIPPED_EXPLICIT`` (override aprobado) no bloquean.

    ``motivos`` es la fuente tipada de ``faltantes``: cuando viene, ``faltantes`` es
    exactamente la tupla de sus textos (se valida al construir). El productor arma la
    evidencia con :func:`evidencia_desde_motivos`, que también deriva ``estados``.
    """

    faltantes: tuple[str, ...]
    estados: Mapping[str, StageReadinessState] = field(default_factory=lambda: MappingProxyType({}))
    motivos: tuple[MotivoDeEtapaPrevia, ...] = ()

    def __post_init__(self) -> None:
        if self.motivos and tuple(self.faltantes) != tuple(m.texto for m in self.motivos):
            raise ValueError("faltantes debe ser la tupla de textos de los motivos")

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


def evidencia_desde_motivos(motivos: Sequence[MotivoDeEtapaPrevia]) -> EvidenciaDeEtapasPrevias:
    """La ÚNICA derivación del mapa tipado: el estado de cada dependencia sale de sus motivos.

    Sin motivos que la nombren, ``COMMITTED_FRESH``; con alguno ``STALE``, ``STALE`` (no
    verificable o desactualizada domina sobre ausente); si no, ``MISSING``. ``faltantes``
    es la tupla de textos en el mismo orden. Ningún paso mira el texto.
    """
    motivos_tuple = tuple(motivos)
    estados: dict[str, StageReadinessState] = {}
    for dep in DEPENDENCIAS_ETAPA_9:
        de_la_dependencia = {m.estado for m in motivos_tuple if dep in m.dependencias}
        if not de_la_dependencia:
            estados[dep] = StageReadinessState.COMMITTED_FRESH
        elif StageReadinessState.STALE in de_la_dependencia:
            estados[dep] = StageReadinessState.STALE
        else:
            estados[dep] = StageReadinessState.MISSING
    return EvidenciaDeEtapasPrevias(
        faltantes=tuple(m.texto for m in motivos_tuple),
        estados=MappingProxyType(estados),
        motivos=motivos_tuple,
    )


def evidencia_de_verificacion_fallida(detalle: str) -> EvidenciaDeEtapasPrevias:
    """No se pudo verificar: las tres dependencias quedan ``STALE`` (nunca ``COMMITTED_FRESH``)."""
    return evidencia_desde_motivos(
        (
            MotivoDeEtapaPrevia(
                codigo=CodigoDeMotivo.VERIFICACION_FALLIDA,
                dependencias=DEPENDENCIAS_ETAPA_9,
                estado=StageReadinessState.STALE,
                texto=f"no se pudieron verificar las etapas previas: {detalle}",
            ),
        )
    )


def estados_para_publicar(
    evidencia: EvidenciaDeEtapasPrevias,
    *,
    run_texgen: bool,
    override_hitl: bool = False,
    interaction_mode: str = "desatendido",
) -> dict[str, str]:
    """El ``estados_etapas_previas`` que publican las DOS superficies de la etapa 9 (un solo esquema).

    ``dependencia → StageReadinessState.value`` con las tres dependencias siempre presentes (una
    ausente del mapa vale lo que dice ``estado_de``: ``MISSING``, fail-closed), ``texgen`` en
    ``NOT_APPLICABLE`` para una corrida parcial y ``SKIPPED_EXPLICIT`` sólo con un override
    aprobado en asistido/remoto (jamás en desatendido).
    """
    completos = {dep: evidencia.estado_de(dep) for dep in DEPENDENCIAS_ETAPA_9}
    completos.update(evidencia.estados)
    normalizada = dataclasses.replace(evidencia, estados=MappingProxyType(completos))
    normalizada = marcar_corrida_parcial(normalizada, run_texgen=run_texgen)
    if override_hitl:
        normalizada = marcar_override_hitl(normalizada, interaction_mode=interaction_mode)
    return {dep: estado.value for dep, estado in normalizada.estados.items()}


_BOM_UTF8 = b"\xef\xbb\xbf"


def _plugins_habilitados_de_bytes(datos: bytes | None) -> list[str] | None:
    """Plugins habilitados, EN ORDEN, según los bytes de un ``plugins.txt``; ``None`` = no hay load order legible.

    El MISMO criterio que ``wrye_bash_asistida.estado_en_plugins_txt`` (concordancia anclada en
    ``tests/test_wrye_bash_asistida.py``): BOM tolerado, el archivo ENTERO validado como UTF-8 estricto
    y la sintaxis delegada en el parser canónico :func:`parse_load_order_bytes` (``*`` activa, ``#``
    comenta, cortes SOLO en ``\\n``, como libloadorder). ``None`` (ausencia probada) no es «vacío».
    """
    if not isinstance(datos, bytes):
        return None
    datos = datos.removeprefix(_BOM_UTF8)
    try:
        datos.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return [entrada.decode("utf-8").strip() for entrada, activo in parse_load_order_bytes(datos) if activo]


def _plugins_habilitados_ordenados(plugins_txt: pathlib.Path) -> list[str] | None:
    """Camino LEGADO (sin perfil): los bytes se leen UNA vez y pasan por el mismo parser que la captura."""
    try:
        datos = plugins_txt.read_bytes()
    except OSError:
        return None
    return _plugins_habilitados_de_bytes(datos)


def _plugins_habilitados(plugins_txt: pathlib.Path) -> set[str] | None:
    ordenados = _plugins_habilitados_ordenados(plugins_txt)
    if ordenados is None:
        return None
    return {p.lower() for p in ordenados}


def descubrir_grupos_de_synthesis(
    *,
    configuracion: PerfilDeSynthesis | None = None,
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
    ruta_settings = configuracion.settings_path if configuracion else settings_path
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

    # Si ya se resolvió el par, usarlo también al descubrir los grupos de una corrida parcial.
    resolved_profile_id: str | None
    if configuracion is not None:
        resolved_profile_id = configuracion.synthesis_profile
    else:
        identificador = os.environ.get("SYNTHESIS_PROFILE_IDENTIFIER", profile_identifier)
        resolved_profile_id = identificador.strip() if isinstance(identificador, str) else None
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
    configuracion: PerfilDeSynthesis | None = None,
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
    Sin settings, busca el grupo predeterminado Synthesis y sus splits.
    Si hay settings pero son inválidos o no se puede verificar el perfil, retorna ()
    para que el guard falle cerrado y no valide con un ESP ajeno.
    """
    grupos = descubrir_grupos_de_synthesis(
        configuracion=configuracion,
        settings_path=settings_path,
        profile_identifier=profile_identifier,
        usar_cwd=usar_cwd,
    )
    group_names = [pathlib.Path(PLUGIN_DE_SYNTHESIS).stem] if grupos is None else list(grupos)
    if not group_names:
        return ()

    # Conservar orden de definición de grupos y orden numérico de splits
    plugins_ordenados: list[str] = []
    for gname in group_names:
        plugins_ordenados.append(f"{gname}.esp")
        patron = re.compile(rf"^{re.escape(gname)}_(?:[2-9]|[1-9][0-9]+)\.esp$", re.IGNORECASE)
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


def _motivos_de_etapa7(
    lista_habilitados: Sequence[str], plugins_de_synthesis: Sequence[str] | None
) -> list[MotivoDeEtapaPrevia]:
    """Etapa 7 sobre la lista ORDENADA de plugins habilitados: presencia, V2, splits y orden de grupos."""
    motivos: list[MotivoDeEtapaPrevia] = []

    def agregar(codigo: CodigoDeMotivo, estado: StageReadinessState, texto: str) -> None:
        motivos.append(
            MotivoDeEtapaPrevia(codigo=codigo, dependencias=(DEPENDENCIA_ETAPA_7,), estado=estado, texto=texto)
        )

    habilitados_set = {p.casefold() for p in lista_habilitados}
    esperados_synthesis: tuple[str, ...]
    if plugins_de_synthesis is None:
        esperados_synthesis = (PLUGIN_DE_SYNTHESIS,)
    elif not plugins_de_synthesis:
        # H1: Configuración V2 no verificable o perfil no encontrado
        agregar(
            CodigoDeMotivo.SYNTHESIS_V2_NO_VERIFICABLE,
            StageReadinessState.STALE,
            "etapa 7 (Synthesis): configuración V2 no verificable o perfil no encontrado en PipelineSettings.json",
        )
        return motivos
    else:
        esperados_synthesis = tuple(plugins_de_synthesis)

    ausentes_synthesis = [p for p in esperados_synthesis if p.casefold() not in habilitados_set]
    if ausentes_synthesis:
        if len(ausentes_synthesis) == 1 and plugins_de_synthesis is None:
            texto = f"etapa 7 (Synthesis): '{PLUGIN_DE_SYNTHESIS}' no está habilitado en el perfil"
        else:
            texto = f"etapa 7 (Synthesis): no está(n) habilitado(s) en el perfil: {', '.join(ausentes_synthesis)}"
        agregar(CodigoDeMotivo.SYNTHESIS_NO_HABILITADO, StageReadinessState.MISSING, texto)
        return motivos
    if not lista_habilitados:
        return motivos

    # H-02: Validar contigüidad de splits y orden de grupos en plugins.txt
    posiciones_por_plugin = {p.casefold(): idx for idx, p in enumerate(lista_habilitados)}
    try:
        grupos = agrupar_salidas(esperados_synthesis)
    except DiffDeActivacionError as exc:
        agregar(CodigoDeMotivo.SYNTHESIS_SALIDA_NO_VERIFICABLE, _STALE, f"etapa 7 (Synthesis): {exc}")
        return motivos

    ultimas_posiciones_grupos: list[tuple[str, int, int]] = []
    for g_base, miembros in grupos.items():
        activos_del_grupo = [p for _, p in sorted(miembros)]
        posiciones = [posiciones_por_plugin[p.casefold()] for p in activos_del_grupo]

        min_p = min(posiciones)
        max_p = max(posiciones)
        if max_p - min_p + 1 != len(posiciones):
            agregar(
                CodigoDeMotivo.SPLITS_NO_CONTIGUOS,
                StageReadinessState.STALE,
                f"etapa 7 (Synthesis): los splits de '{g_base}' no son contiguos en plugins.txt",
            )

        pos_prev = -1
        for p in activos_del_grupo:
            pos = posiciones_por_plugin[p.casefold()]
            if pos < pos_prev:
                agregar(
                    CodigoDeMotivo.SPLITS_DESORDENADOS,
                    StageReadinessState.STALE,
                    f"etapa 7 (Synthesis): los splits de '{g_base}' no están ordenados ascendentemente en plugins.txt",
                )
                break
            pos_prev = pos

        ultimas_posiciones_grupos.append((g_base, min_p, max_p))

    for i in range(len(ultimas_posiciones_grupos)):
        for j in range(i + 1, len(ultimas_posiciones_grupos)):
            g_i, _, max_i = ultimas_posiciones_grupos[i]
            g_j, min_j, _ = ultimas_posiciones_grupos[j]
            if min_j < max_i:
                agregar(
                    CodigoDeMotivo.ORDEN_DE_GRUPOS,
                    StageReadinessState.STALE,
                    f"etapa 7 (Synthesis): orden de grupos invertido en plugins.txt: '{g_j}' aparece antes que '{g_i}'",
                )
    return motivos


def _motivo_etapa6(codigo: CodigoDeMotivo, estado: StageReadinessState, texto: str) -> MotivoDeEtapaPrevia:
    return MotivoDeEtapaPrevia(codigo=codigo, dependencias=(DEPENDENCIA_ETAPA_6,), estado=estado, texto=texto)


def _motivo_etapa8(codigo: CodigoDeMotivo, estado: StageReadinessState, texto: str) -> MotivoDeEtapaPrevia:
    return MotivoDeEtapaPrevia(codigo=codigo, dependencias=(DEPENDENCIA_ETAPA_8,), estado=estado, texto=texto)


_TEXTO_BASHED_PATCH_NO_HABILITADO = f"etapa 6 (Wrye Bash): '{PLUGIN_DE_WRYE_BASH}' no está habilitado en el perfil"


def _es_directorio_utilizable(ruta: pathlib.Path | None) -> bool:
    if not isinstance(ruta, pathlib.Path):
        return False
    try:
        return ruta.is_dir()
    except OSError:
        return False


def verificar_etapas_previas_de_lods(
    *,
    plugins_txt: pathlib.Path | None,
    modlist_txt: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    overwrite_dir: pathlib.Path | None,
    plugins_de_synthesis: Sequence[str] | None = None,
    configuracion_synthesis: PerfilDeSynthesis | None = None,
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
    ``capturar_perfil`` (cero TOCTOU). Sin ``perfil`` se conserva íntegro el
    contrato legado por ruta, fail-closed; con ``perfil`` y ``game`` o ``mo2`` en
    ``None`` la etapa 6 es ``STALE`` con un motivo que nombra la raíz faltante
    (P1-C L5): nunca se degrada en silencio al chequeo legado.

    **Con ``perfil`` (P1-C L4) la captura es la ÚNICA lectura del load order de este
    verificador**: la habilitación del Bashed Patch (6), la etapa 7 y el ``modlist.txt``
    de la 8 salen de la captura con el parser canónico de bytes, sin releer
    ``plugins_txt`` ni antes ni después. Captura fallida ⇒ 6, 7 y 8 ``STALE``;
    ``plugins.txt`` capturado ausente o ilegible ⇒ 6 y 7 ``STALE``; nunca un segundo
    intento por ruta. ``plugins_txt`` sólo se lee en el camino legado (sin ``perfil``).
    Si ``plugins_txt`` (el archivo RESUELTO que usa el runner) no es
    ``perfil/plugins.txt`` —un enlace en el perfil apunta a otro archivo—, la captura
    leería OTRO load order: no se captura y es la misma falla (6, 7 y 8 ``STALE``).

    La etapa 6 se evalúa con ESA MISMA captura (D4): :func:`stage_readiness.evaluar_etapa6`
    la recibe por parámetro obligatorio y sólo relee el disco para comprobar que el perfil no
    cambió desde la foto, así que 6, 7 y 8 se acreditan sobre el mismo load order.

    Cada faltante es un :class:`MotivoDeEtapaPrevia`; la evidencia se arma con
    :func:`evidencia_desde_motivos`, que deriva ``estados`` de los códigos.
    """
    motivos_de_lectura: list[MotivoDeEtapaPrevia] = []
    motivos6: list[MotivoDeEtapaPrevia] = []
    motivos7: list[MotivoDeEtapaPrevia] = []
    motivos8: list[MotivoDeEtapaPrevia] = []
    bashed_habilitado: bool | None = None

    # --- Captura ÚNICA del perfil: con perfil, es la ÚNICA lectura del load order ---
    captura: dict[str, bytes | None] | None = None
    fallo_captura = False
    if (
        isinstance(perfil, pathlib.Path)
        and isinstance(plugins_txt, pathlib.Path)
        and plugins_txt != perfil / "plugins.txt"
    ):
        # El runner lee ``plugins_txt`` (ya RESUELTO: un enlace en el perfil apunta a otro
        # archivo); la captura leería ``perfil/plugins.txt``, que es OTRO load order. Sin foto
        # del archivo que usa DynDOLOD no se prueba ninguna etapa (CodeRabbit #1194).
        logger.warning(
            "etapa 9 STALE: el plugins.txt del runner (%s) no es el del perfil capturado (%s)",
            plugins_txt,
            perfil / "plugins.txt",
            extra={"pipeline_stage": 9, "tx_id": None},
        )
        fallo_captura = True
    elif isinstance(perfil, pathlib.Path):
        try:
            captura = stage_readiness.capturar_perfil(perfil)
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            logger.warning(
                "etapa 9 STALE: no se pudo capturar el perfil activo: %s",
                exc,
                extra={"pipeline_stage": 9, "tx_id": None},
            )
            fallo_captura = True

    lista_habilitados: list[str] | None = None
    if fallo_captura:
        # Sin foto no hay load order que probar para NINGUNA etapa, y tampoco se relee el disco.
        motivos7.append(
            MotivoDeEtapaPrevia(
                codigo=CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA,
                dependencias=(DEPENDENCIA_ETAPA_7,),
                estado=StageReadinessState.STALE,
                texto=(
                    "etapa 7 (Synthesis): STALE — no se pudo capturar el plugins.txt del perfil para verificar "
                    "los plugins de Synthesis"
                ),
            )
        )
    else:
        if captura is not None:
            lista_habilitados = _plugins_habilitados_de_bytes(captura["plugins.txt"])
        elif plugins_txt is not None:
            lista_habilitados = _plugins_habilitados_ordenados(plugins_txt)
        if lista_habilitados is None:
            motivos_de_lectura.append(
                MotivoDeEtapaPrevia(
                    codigo=CodigoDeMotivo.PLUGINS_TXT_ILEGIBLE,
                    dependencias=(DEPENDENCIA_ETAPA_6, DEPENDENCIA_ETAPA_7),
                    estado=StageReadinessState.STALE,
                    texto=(
                        "no se pudo leer el plugins.txt del perfil MO2 activo: sin load order no hay forma de "
                        "probar las etapas 6 (Wrye Bash) y 7 (Synthesis)"
                    ),
                )
            )
        else:
            bashed_habilitado = PLUGIN_DE_WRYE_BASH.casefold() in {p.casefold() for p in lista_habilitados}
            motivos7 = _motivos_de_etapa7(lista_habilitados, plugins_de_synthesis)
            if captura is not None and perfil is not None and not motivos7:
                try:
                    salidas7 = plugins_de_synthesis or (PLUGIN_DE_SYNTHESIS,)
                    # Hay perfiles históricos sin mod administrado. El ganador y el
                    # recibo determinan si es obligatorio, el orden rige en todos.
                    verificar_synthesis_activa(
                        activacion=calcular_diff_de_captura(captura=captura, salidas=salidas7, administrada=False),
                        configuracion=configuracion_synthesis,
                        salidas=salidas7,
                        perfil=perfil,
                        captura=captura,
                        mods_dir=mods_dir,
                        overwrite=overwrite_dir,
                        game=game if _es_directorio_utilizable(game) else None,
                    )
                except (OSError, ValueError, RuntimeError, SynthesisValidationError) as exc:
                    motivos7.append(
                        MotivoDeEtapaPrevia(
                            codigo=CodigoDeMotivo.SYNTHESIS_SALIDA_NO_VERIFICABLE,
                            dependencias=(DEPENDENCIA_ETAPA_7,),
                            estado=_MISSING if isinstance(exc, FileNotFoundError) else _STALE,
                            texto=f"etapa 7 (Synthesis): {exc}",
                        )
                    )

    # P1-C L5: con ``perfil`` (no legado) el recibo de la etapa 6 necesita las dos raíces; la que
    # falte se nombra en el motivo, en vez de degradar en silencio al chequeo legado.
    raices_faltantes: tuple[str, ...] = ()
    if captura is not None and lista_habilitados is not None:
        raices_faltantes = tuple(
            nombre
            for nombre, valor in (("la carpeta de Skyrim", game), ("la carpeta de la instancia de MO2", mo2))
            if not _es_directorio_utilizable(valor)
        )

    # --- Etapa 6: recibo CAS + huella filtrando outputs 7/8/9 + SHA-256 ----
    if fallo_captura:
        # Una captura fallida nunca puede acreditar frescura: no se cae al camino legado.
        motivos6.append(
            _motivo_etapa6(
                CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA,
                StageReadinessState.STALE,
                "etapa 6 (Wrye Bash): STALE — no se pudo capturar el perfil para verificar "
                "el recibo, la huella y el SHA-256 del ganador",
            )
        )
    elif lista_habilitados is None:
        # El load order ilegible (o ausente en la captura) ya deja la etapa 6 STALE: sin load
        # order no hay recibo que comparar y ``evaluar_etapa6`` no puede acreditar nada.
        pass
    elif captura is not None and raices_faltantes:
        if bashed_habilitado is False:
            motivos6.append(
                _motivo_etapa6(
                    CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO,
                    StageReadinessState.MISSING,
                    _TEXTO_BASHED_PATCH_NO_HABILITADO,
                )
            )
        motivos6.append(
            _motivo_etapa6(
                CodigoDeMotivo.RAIZ_FALTANTE_ETAPA6,
                StageReadinessState.STALE,
                f"etapa 6 (Wrye Bash): STALE — falta {' y '.join(raices_faltantes)}: sin esa ruta no se puede "
                "comprobar que el Bashed Patch esté al día (revisala en la configuración de Sky-Claw)",
            )
        )
    elif captura is not None:
        from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto

        # Con las TRES raíces el veredicto lo dicta el verificador; el assert
        # estrecha el tipo para ``evaluar_etapa6`` sin inventar un fallback.
        assert isinstance(perfil, pathlib.Path)
        assert isinstance(game, pathlib.Path)
        assert isinstance(mo2, pathlib.Path)
        salidas_plugins = tuple(
            dict.fromkeys((*(plugins_de_synthesis or (PLUGIN_DE_SYNTHESIS,)), *OUTPUTS_PLUGINS_POSTERIORES))
        )
        try:
            grupos = tuple(
                agrupar_salidas(plugins_de_synthesis if plugins_de_synthesis is not None else (PLUGIN_DE_SYNTHESIS,))
            )
        except DiffDeActivacionError:
            # La etapa 7 ya informa el error. Ante la duda no excluir nombres de las entradas de Wrye Bash.
            grupos = ()
        estado6 = stage_readiness.evaluar_etapa6(
            perfil=perfil,
            game=game,
            mo2=mo2,
            mods_dir=mods_dir,
            outputs_plugins=salidas_plugins,
            grupos_synthesis=grupos,
            outputs_mods=OUTPUTS_MODS_POSTERIORES,
            almacen=almacen if almacen is not None else almacen_por_defecto(),
            captura=captura,
        )
        if estado6 is not StageReadinessState.COMMITTED_FRESH or bashed_habilitado is False:
            # El estado lo dicta el verificador; si su veredicto no es bloqueante pero el
            # load order dice «deshabilitado», las dos lecturas se contradicen: STALE.
            bloqueante = estado6 if estado6 in _ESTADOS_BLOQUEANTES else StageReadinessState.STALE
            if bashed_habilitado is False:
                motivos6.append(
                    _motivo_etapa6(
                        CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO, bloqueante, _TEXTO_BASHED_PATCH_NO_HABILITADO
                    )
                )
            else:
                motivos6.append(
                    _motivo_etapa6(
                        CodigoDeMotivo.ETAPA6_SIN_FRESCURA,
                        bloqueante,
                        f"etapa 6 (Wrye Bash): {bloqueante.value} — el recibo, la huella o el SHA-256 del ganador "
                        "no acreditan frescura para la etapa 9",
                    )
                )
    elif bashed_habilitado is False:
        motivos6.append(
            _motivo_etapa6(
                CodigoDeMotivo.BASHED_PATCH_NO_HABILITADO,
                StageReadinessState.MISSING,
                _TEXTO_BASHED_PATCH_NO_HABILITADO,
            )
        )

    # --- Etapa 8: overlay real, pero con los BYTES de la captura ------------
    if fallo_captura:
        motivos8.append(
            _motivo_etapa8(
                CodigoDeMotivo.CAPTURA_DE_PERFIL_FALLIDA,
                StageReadinessState.STALE,
                "etapa 8 (No Grass In Objects): STALE — no se pudo capturar el modlist.txt "
                "para verificar el overlay de grass",
            )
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
                    motivos8.append(
                        _motivo_etapa8(
                            CodigoDeMotivo.MODLIST_CAPTURADA_INVALIDA,
                            StageReadinessState.STALE,
                            "etapa 8 (No Grass In Objects): STALE — la captura de modlist.txt no es "
                            "verificable; el overlay de grass no puede darse por bueno",
                        )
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
            motivos8.append(
                _motivo_etapa8(
                    CodigoDeMotivo.GRASS_CACHE_NO_VISIBLE,
                    StageReadinessState.MISSING,
                    "etapa 8 (No Grass In Objects): no hay cache de grass normal visible en overwrite/Grass ni en un "
                    "mod habilitado (se exige un *.cgid con nombre de celda, no vacío y ganador del overlay; las "
                    "cachés estacionales .WIN/.SPR/.SUM/.AUT.cgid no cuentan)",
                )
            )

    return evidencia_desde_motivos((*motivos_de_lectura, *motivos6, *motivos7, *motivos8))


async def evidencia_de_etapas_previas(verificar: Callable[[], EvidenciaDeEtapasPrevias]) -> EvidenciaDeEtapasPrevias:
    """Corre ``verificar`` (I/O de disco) fuera del loop y devuelve la evidencia TIPADA entera.

    Es la ÚNICA puerta de las superficies que lanzan la etapa 9 (tool del agente y
    dispatcher de la GUI): las dos comparten así el mismo fail-closed y publican el
    estado de cada dependencia desde los motivos tipados, nunca desde el texto. Un
    error al verificar —o un verificador que no devuelve la evidencia tipada— es
    ``VERIFICACION_FALLIDA``: las tres dependencias ``STALE``, nunca "está".
    """
    try:
        evidencia = await asyncio.to_thread(verificar)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- el guard no puede abrirse por un error de lectura
        logger.warning("no se pudieron verificar las etapas previas de la etapa 9", exc_info=True)
        return evidencia_de_verificacion_fallida(str(exc))
    if not isinstance(evidencia, EvidenciaDeEtapasPrevias):
        tipo = type(evidencia).__name__
        logger.warning("el verificador de etapas previas devolvió %s en vez de la evidencia tipada", tipo)
        return evidencia_de_verificacion_fallida(f"el verificador devolvió {tipo} en vez de la evidencia tipada")
    return evidencia
