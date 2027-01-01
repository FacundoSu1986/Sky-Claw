"""Modelos Pydantic para validación de parámetros de herramientas.

Este módulo contiene todos los esquemas de validación para las herramientas del agente.
Extraído de tools.py como parte de la refactorización M-13.

TASK-011 Single Source of Truth:
- All tool parameter models use ConfigDict(strict=True).
- ``_clean_schema()`` sanitizes Pydantic JSON schemas for LLM APIs.
- ``model_json_schema()`` is the single source for ``input_schema``.
"""

from __future__ import annotations

import pathlib
import re
from typing import Any, Literal

import pydantic
from pydantic import field_validator

from sky_claw.local.crash_juego.sesion import PATRON_DE_CRASH_ID
from sky_claw.local.tools.bodyslide_headless import validar_nombre_de_grupo
from sky_claw.local.tools.xedit_bridge_client import PATRON_PLUGIN

from .xedit_policy import XEditAgentScriptName

# ---------------------------------------------------------------------------
# Schema sanitization for LLM tool-use APIs
# ---------------------------------------------------------------------------

# Keys that Anthropic/OpenAI tool-use APIs reject or ignore.
_REJECTED_KEYS = frozenset({"title", "$defs"})


def _clean_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Sanitize a Pydantic ``model_json_schema()`` for LLM tool-use APIs.

    Removes metadata fields that Anthropic and OpenAI reject or ignore,
    such as ``title`` and ``$defs``.  Recursively cleans nested dicts
    and lists so the final schema is clean at every depth.

    Args:
        schema: Raw output of ``SomeModel.model_json_schema()``.

    Returns:
        A cleaned schema safe for ``tools[].input_schema``.
    """

    def _clean(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: _clean(v) for k, v in obj.items() if k not in _REJECTED_KEYS}
        if isinstance(obj, list):
            return [_clean(item) for item in obj]
        return obj

    return _clean(schema)


# ---------------------------------------------------------------------------
# Path validation helper
# ---------------------------------------------------------------------------


def _validate_sandbox_path(v: str) -> str:
    """Valida solo la FORMA de la ruta de un archivo de mod: absoluta y sin caracteres de control.

    La pertenencia al sandbox NO se decide acá: la decide el ``PathValidator`` del
    ``FomodInstaller`` (``preview``, ``install`` y ``read_fomod_xml`` validan antes de
    tocar el archivo), con las raíces reales de la sesión (instancia MO2, juego, estado).
    Una segunda lista fija acá divergía de esa y bloqueaba toda instalación (P19 del
    rig MVP, 10/12/2026). Ancla: ``tests/test_rutas_de_archivo_del_agente.py``.
    """
    if any(ord(c) < 0x20 for c in v):
        raise ValueError("La ruta del archivo tiene caracteres de control.")
    ruta = pathlib.PureWindowsPath(v) if "\\" in v or ":" in v else pathlib.PurePath(v)
    if not ruta.is_absolute():
        raise ValueError(f"La ruta del archivo tiene que ser absoluta: '{v}'")
    return v


# ---------------------------------------------------------------------------
# Pydantic parameter models (all strict=True)
# ---------------------------------------------------------------------------


class SearchModParams(pydantic.BaseModel):
    """Parameters for the ``search_mod`` tool."""

    model_config = pydantic.ConfigDict(strict=True)

    mod_name: str = pydantic.Field(min_length=1, max_length=256, pattern=r"^[a-zA-Z0-9_. \-'%()\[\]]+$")


# `ProfileParams` y `LaunchGameParams` vivían acá y exponían el perfil MO2 como
# argumento del tool. Se eliminaron: el perfil queda FIJO durante la sesión (spec del
# PR #454) y el registry lo inyecta desde `AsyncToolRegistry(mo2_profile=…)`, así que
# devolvérselo al LLM como parámetro contradecía el contrato y era la vía por la que
# `check_load_order`/`detect_conflicts`/`run_loot_sort`/`launch_game` terminaban
# operando sobre otro perfil. Los tools que perdieron su único campo ya no declaran
# `params_model`. La validación del nombre (antes el `pattern` de estos modelos) vive
# ahora en `AsyncToolRegistry.__init__` vía `assert_safe_component`, que es el único
# punto por el que el perfil entra. Ancla: `tests/test_perfil_sesion_invariante.py`.


class InstallModParams(pydantic.BaseModel):
    """Parameters for the ``install_mod`` tool."""

    model_config = pydantic.ConfigDict(strict=True)

    nexus_id: int = pydantic.Field(gt=0)
    version: str = pydantic.Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.\-]+$")


class XEditAnalysisParams(pydantic.BaseModel):
    """Parámetros del tool LLM ``run_xedit_script``."""

    model_config = pydantic.ConfigDict(strict=True)

    # El Literal es la misma fuente de verdad que consume el handler: el schema
    # anuncia exactamente las capacidades que la ejecución acepta.
    script_name: XEditAgentScriptName
    # SEGURIDAD: limita el tamaño del argv que terminará recibiendo SSEEdit.exe.
    plugins: list[str] = pydantic.Field(min_length=1, max_length=50)


#: Timeout máximo del motor del bridge en el agente LLM. Más el margen del agente
#: (``xedit_bridge_tools.MARGEN_LLM_S``) tiene que vencer ANTES que el round del router
#: (``DEFAULT_TOOL_ROUND_TIMEOUT``), que cancela la tool. La GUI no tiene ese corte y admite 120.
TIMEOUT_MAXIMO_LLM = 80


class AuditarPluginNativoParams(pydantic.BaseModel):
    """Parámetros del tool LLM ``auditar_plugin_nativo`` (xEdit Bridge, ADR 0018; read-only)."""

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    plugin: str = pydantic.Field(min_length=5, max_length=255, pattern=PATRON_PLUGIN)
    timeout: int | None = pydantic.Field(default=None, ge=5, le=TIMEOUT_MAXIMO_LLM)


class AdmitirPluginNativoParams(pydantic.BaseModel):
    """Parámetros del tool LLM ``admitir_plugin_nativo``: solo el plugin.

    MO2 y el perfil los pone Sky-Claw desde su configuración; el LLM no elige de dónde se copia.
    """

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    plugin: str = pydantic.Field(min_length=5, max_length=255, pattern=PATRON_PLUGIN)


class DownloadModParams(pydantic.BaseModel):
    """Parameters for the ``download_mod`` tool."""

    model_config = pydantic.ConfigDict(strict=True)

    nexus_id: int = pydantic.Field(gt=0)
    file_id: int | None = pydantic.Field(None, gt=0)


class SearchNexusParams(pydantic.BaseModel):
    """Parameters for the ``search_nexus`` tool (read-only Nexus discovery)."""

    model_config = pydantic.ConfigDict(strict=True)

    # Free-text query OR a Nexus mod URL/ID. Relaxed charset so the LLM can
    # pass real mod names and full URLs; this value is never used as a shell
    # arg or a path — it is URL-encoded into a Brave query and sanitized.
    query: str = pydantic.Field(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f]+$")
    min_downloads: int | None = pydantic.Field(default=None, ge=0)
    limit: int = pydantic.Field(default=5, ge=1, le=10)


class PreviewInstallerParams(pydantic.BaseModel):
    """Parameters for the ``preview_mod_installer`` tool.

    SECURITY: Uses sandbox path validation instead of weak regex.
    """

    model_config = pydantic.ConfigDict(strict=True)

    archive_path: str = pydantic.Field(min_length=1, max_length=512)

    @field_validator("archive_path")
    @classmethod
    def validate_archive_path(cls, v: str) -> str:
        return _validate_sandbox_path(v)


class InstallFromArchiveParams(pydantic.BaseModel):
    """Parameters for the ``install_mod_from_archive`` tool.

    SECURITY: Uses sandbox path validation instead of weak regex.
    """

    model_config = pydantic.ConfigDict(strict=True)

    archive_path: str = pydantic.Field(min_length=1, max_length=512)

    @field_validator("archive_path")
    @classmethod
    def validate_archive_path(cls, v: str) -> str:
        return _validate_sandbox_path(v)

    selections: dict[str, list[str]] = pydantic.Field(default_factory=dict)


class ResolveFomodParams(pydantic.BaseModel):
    """Parameters for the ``resolve_fomod`` tool.

    SECURITY: Uses sandbox path validation instead of weak regex.
    """

    model_config = pydantic.ConfigDict(strict=True)

    archive_path: str = pydantic.Field(min_length=1, max_length=512)

    @field_validator("archive_path")
    @classmethod
    def validate_archive_path(cls, v: str) -> str:
        return _validate_sandbox_path(v)

    selections: dict[str, list[str]] = pydantic.Field(default_factory=dict)


class SetupToolsParams(pydantic.BaseModel):
    """Parameters for the ``setup_tools`` tool."""

    model_config = pydantic.ConfigDict(strict=True)

    tools: list[str] = pydantic.Field(
        default_factory=lambda: ["loot", "xedit", "pandora", "bodyslide", "ngio"],
        description=(
            "List of tools to install. Supported: 'loot', 'xedit', 'pandora', 'bodyslide', "
            "'ngio' (dependencias del precache de grass: NGIO-NG + Address Library + "
            "Grass Cache Helper NG en AE), 'community_shaders' (Community Shaders core + "
            "Address Library + SSE Engine Fixes; requiere Skyrim SE 1.5.97 o AE 1.6.1170+, "
            "SKSE instalado, sin ENB, y el preloader de Engine Fixes en la raíz del juego). "
            "'community_shaders' NO está en el default: sus prerrequisitos no los puede "
            "satisfacer Sky-Claw solo — se despacha por nombre explícito. "
            "'synthesis' (Synthesis CLI compilado desde fuentes; requiere synthesis_dotnet_path "
            "x64 y synthesis_git_path en la config, y cada acceso de red pide aprobación) "
            "tampoco está en el default: se pide por nombre explícito, corre como trabajo en "
            "segundo plano y su resultado se consulta con synthesis_status."
        ),
    )


# T2-03 — pattern restrictivo para profiles elegidos por el LLM.
# Caracteres permitidos: alfanumericos (A-Z, a-z, 0-9), underscore (_),
# punto (.), guion (-) y espacio. Antes permitiamos `'%()[]` lo que abria
# chains de injection contextual (directorios con esos caracteres rompen
# parsers de loadorder.txt o argumentos de subprocess de LOOT/xEdit). La UI
# humana puede usar otro path para profiles con caracteres especiales (esos
# no son LLM-controlled).
_SAFE_NAME_PATTERN = r"^[a-zA-Z0-9_.\- ]+$"

# PR #141 review fix: para mod_name de mods EXISTENTES (toggle/uninstall),
# el LLM tiene que poder hablar de nombres reales de Nexus que contienen
# apostrofos y parentesis: "powerofthree's Tweaks", "Mod Name (SE)", etc.
# El pattern original `_SAFE_NAME_PATTERN` rechazaba esos mods validos.
# Para esos casos usamos el pattern menos restrictivo (mismo que el path
# component validator `assert_safe_component` usa) — rechaza solo
# separadores de path, control chars y caracteres null. La proteccion real
# contra shell injection esta en los handlers (subprocess sin shell=True,
# args como lista). Aqui solo evitamos cosas que rompan path resolution.
_EXISTING_MOD_NAME_PATTERN = r"^[^/\\:*?\"<>|\x00-\x1f]+$"


class GenerateBashedPatchParams(pydantic.BaseModel):
    """Parámetros de la tool ``generate_bashed_patch`` (etapa 6 asistida, ADR 0016).

    ``fase`` es el ÚNICO argumento que el LLM elige, y a propósito: en la vía asistida ninguna
    fase muta el parche ni el perfil, y si el operador habilitó el build headless ``preparar``
    construye recién con su aprobación (``preparar`` entrega instrucciones y persiste el testigo previo en
    el estado por usuario; ``verificar`` emite el veredicto por evidencia en disco). El
    perfil NO se expone —lo fija el registry por sesión— y el ``testigo_previo`` tampoco
    (A-4): el servicio lee el testigo durable guardado por la fase 1 en disco (PR D de ADR
    0016 §7) en vez de aceptar un hash que el modelo podría inventar.
    """

    # `extra="forbid"` y no `ignore`: si el modelo manda `profile` o un `testigo_previo`
    # inventado tiene que recibir un rechazo, no un silencio. Un
    # campo ignorado deja al LLM creyendo que eligió el perfil (spec de #454) o que probó
    # frescura; es el mismo criterio que `DiagnosticarParallaxParams`.
    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    fase: Literal["preparar", "verificar"] = pydantic.Field(
        default="preparar",
        description=(
            "preparar: devuelve los pasos que el operador debe hacer en la GUI de Wrye Bash "
            "lanzado desde MO2, más el testigo previo del artefacto; si el operador habilitó el build "
            "headless experimental, le pide su aprobación y construye. "
            "verificar: revisa el artefacto y el plugins.txt del perfil y emite el veredicto."
        ),
    )


class AnalyzeConflictsParams(pydantic.BaseModel):
    """Parameters for the ``analyze_esp_conflicts`` tool."""

    model_config = pydantic.ConfigDict(strict=True)

    plugins: list[str] | None = pydantic.Field(
        default=None,
        description="Specific plugins to analyze. If omitted, uses all enabled plugins from the profile.",
    )


# `ModNameParams` también vivía acá. Además de exponer `profile`, era código muerto:
# estaba exportado en `__all__` y en el facade, pero ningún `ToolDescriptor` lo
# registraba. Se eliminó junto con el resto de la familia.


class DiagnosticarCrashParams(pydantic.BaseModel):
    """Parámetros de ``diagnosticar_crash``. El perfil no es uno: es el de la sesión, y mandarlo se rechaza."""

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    crash_id: str | None = pydantic.Field(
        default=None,
        pattern=PATRON_DE_CRASH_ID,
        description="Id de un crash anterior, tomado de otros_crashes. Sin él, se diagnostica el último.",
    )


class DiagnosticarParallaxParams(pydantic.BaseModel):
    """Parámetros de ``diagnosticar_parallax_perfil`` (NP-A0h).

    El perfil NO es un parámetro: queda fijo durante la sesión (spec del PR #454), igual que en el resto de los tools que tocan un
    perfil. ``extra="forbid"`` hace que un ``profile`` mandado por el modelo se rechace en vez de ignorarse en silencio.
    """

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    mod: str = pydantic.Field(
        min_length=1,
        max_length=256,
        pattern=_EXISTING_MOD_NAME_PATTERN,
        description="Nombre de la carpeta del mod cuyas texturas *_n.dds mediría el generador nativo de parallax.",
    )


class EvaluarElegibilidadParallaxParams(pydantic.BaseModel):
    """Parámetros de ``evaluar_parallax_elegibilidad`` (NP-A0k).

    Igual que ``DiagnosticarParallaxParams``: el perfil NO es un parámetro (queda fijo durante la sesión) y tampoco el plazo de la
    lectura, que fija la función compartida. ``extra="forbid"`` hace que un campo de más mandado por el modelo se rechace en vez de
    ignorarse en silencio.
    """

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    mod: str = pydantic.Field(
        min_length=1,
        max_length=256,
        pattern=_EXISTING_MOD_NAME_PATTERN,
        description="Nombre de la carpeta del mod cuyas texturas *_n.dds se evaluarían contra las mallas del perfil.",
    )


class ToggleModParams(pydantic.BaseModel):
    """Parameters for toggling a mod.

    PR #141 review fix: relaxed `mod_name` pattern to allow real Nexus mod
    names like ``powerofthree's Tweaks`` and ``Mod (SE)``.
    """

    model_config = pydantic.ConfigDict(strict=True)

    mod_name: str = pydantic.Field(min_length=1, max_length=256, pattern=_EXISTING_MOD_NAME_PATTERN)
    enable: bool


class GenerateLodsParams(pydantic.BaseModel):
    """Parámetros de la tool ``generate_lods`` (etapa 9: TexGen + DynDOLOD, #661).

    ``interaction_mode`` es OBLIGATORIO y sin default a propósito: el modo
    desatendido opera la GUI por UI Automation y el asistido exige a alguien en
    la PC, así que el modelo tiene que elegirlo explícitamente.
    """

    model_config = pydantic.ConfigDict(strict=True)

    interaction_mode: Literal["desatendido", "asistido"] = pydantic.Field(
        description=(
            "'desatendido': Sky-Claw opera TexGen/DynDOLOD solo (por UI Automation) tras una aprobación remota "
            "de la configuración por este mismo canal; es el modo para cuando el operador NO está frente a la PC. "
            "'asistido': un humano tiene que operar la ventana de la herramienta en la PC."
        ),
    )
    preset: Literal["Low", "Medium", "High"] = pydantic.Field(
        default="Medium",
        description=(
            "Preset de calidad de DynDOLOD. En modo desatendido tiene que coincidir con el que la herramienta "
            "tiene guardado (si no, la corrida se corta con PRESET_MISMATCH y el mensaje dice cuál es)."
        ),
    )
    run_texgen: bool = pydantic.Field(default=True, description="Correr TexGen antes de DynDOLOD.")
    create_snapshot: bool = pydantic.Field(
        default=True,
        description="Apartar los mods de LOD previos para poder revertir si la corrida falla.",
    )


class BodySlideBatchParams(pydantic.BaseModel):
    """Parameters for the ``run_bodyslide`` tool (M-03 BodySlideRunner)."""

    model_config = pydantic.ConfigDict(strict=True)

    group: str = pydantic.Field(
        default="CBBE",
        min_length=1,
        max_length=128,
        pattern=_SAFE_NAME_PATTERN,
        description="BodySlide preset group name.",
    )
    output_path: str = pydantic.Field(
        default="meshes",
        min_length=1,
        max_length=256,
        description=(
            "Legacy hint, ignored as a destination: Sky-Claw builds in its own per-run directory and "
            "publishes the result to the MO2 mod 'Sky-Claw BodySlide Output'. Leave the default."
        ),
    )
    preset: str | None = pydantic.Field(
        default=None,
        description=(
            "BodySlide preset to build with (forwarded as -p). The body style is the operator's choice: "
            "never pick one yourself. If you omit it, nothing runs and the result lists the group's verified "
            "presets, the saved one and a suggestion: show them and ask the operator which one to use. "
            "Building with a chosen preset only works once BodySlide containment is enabled "
            "(construccion_habilitada); until then a preset given here does not build, so save the "
            "operator's answer with save_bodyslide_preset instead. A preset given here must be the saved one."
        ),
    )
    build_morphs: bool = pydantic.Field(
        default=True,
        description=(
            "Emit .tri morph files (forwarded as -tri). On by default: without it BodySlide builds "
            "meshes with no morph data, which OBody NG / RaceMenu need to deform bodies at runtime."
        ),
    )

    @field_validator("preset")
    @classmethod
    def _preset_es_un_nombre_seguro(cls, v: str | None) -> str | None:
        """Mismo vocabulario que ``group``, aplicado por validador y no por ``pattern``.

        Pydantic v2 rechaza aplicar una constraint de string sobre un tipo unión
        (``str | None``), así que el chequeo se hace acá en vez de en el ``Field``.
        No es sanitización de shell —``create_subprocess_exec`` no pasa por shell—
        sino el mismo criterio de nombre razonable que ya rige para ``group``.
        """
        if v is None:
            return None
        if not (1 <= len(v) <= 128) or not re.fullmatch(_SAFE_NAME_PATTERN, v):
            raise ValueError("preset must be a safe name (letters, digits, spaces, '_', '.', '-'), 1-128 chars")
        return v

    @field_validator("output_path")
    @classmethod
    def _output_path_stays_relative(cls, v: str) -> str:
        """Reject absolute / drive-anchored / traversal output paths.

        PR #171 review (Codex P1): ``output_path`` is forwarded to
        ``BodySlide.exe -o`` with the game directory as cwd. An absolute
        path, a drive-relative path (``C:evil``), a UNC share, or ``..``
        segments would direct generated meshes outside the sandbox.

        U-04: el valor ya no llega literal a ``-o`` (ver el ``description``
        del campo), pero la validación se conserva sin cambios — no hay
        motivo para relajar un chequeo de sandboxing existente sólo porque
        cambió el consumidor.
        """
        candidate = pathlib.PureWindowsPath(v)
        if candidate.is_absolute() or candidate.drive or v.startswith(("/", "\\")):
            raise ValueError("output_path must be a relative path (no absolute paths, drive letters, or UNC shares)")
        if ".." in candidate.parts:
            raise ValueError("output_path must not contain '..' traversal segments")
        return v

    @field_validator("group")
    @classmethod
    def _group_is_not_a_bare_dot_segment(cls, v: str) -> str:
        """Reject ``"."`` / ``".."`` as the full value.

        U-04: ``group`` es un componente de ruta (``output_targets.bodyslide_output_target``, el destino
        por defecto del runner aislado) y un token del argv.
        ``_SAFE_NAME_PATTERN`` ya bloquea separadores de ruta, así que ningún
        valor puede formar MÁS de un componente — pero sí permite ``.``
        (nombres reales como "Preset 1.0"), y un valor de solo puntos es
        exactamente el componente especial que el filesystem resuelve como
        "acá mismo"/"un nivel arriba". Mismo chequeo que ``output_path`` ya
        aplica para ``..`` (PR #171), acá para un campo que antes no tocaba
        el filesystem.
        """
        if v in {".", ".."}:
            raise ValueError("group must not be a bare '.' or '..' path segment")
        # PR 2c-2a: el schema rechaza exactamente lo que rechaza el contrato. Las
        # reglas Win32 del grupo (punto o espacio final, espacios alrededor,
        # dispositivos reservados con y sin extensión) tienen UNA implementación,
        # la del contrato: copiarlas acá reabriría la divergencia por la que el
        # servicio rechazaba dentro del lock lo que el schema había aceptado.
        # ``HeadlessContractError`` es un ``ValueError``: pydantic lo reporta.
        return validar_nombre_de_grupo(v)


class BodySlideGanadorParams(pydantic.BaseModel):
    """Parameters for the ``save_bodyslide_winner`` tool (BodySlide PR 4c-2, D-N7).

    La clave es la grafía de la salida en conflicto (``OutputPath\\\\OutputFile`` en
    minúsculas, D-N2) y el outfit, el candidato que el operador eligió. Ninguno de
    los dos pasa por ``_SAFE_NAME_PATTERN``: las claves son rutas con separadores
    y los outfits admiten espacios y paréntesis. La validación fina vive en
    :func:`guardar_ganador_de_clave` (vacío o caracteres de control no se guardan)
    y el handler la corre ANTES de pedir aprobación, igual que el preset.
    """

    model_config = pydantic.ConfigDict(strict=True)

    group: str = pydantic.Field(
        min_length=1,
        max_length=128,
        pattern=_SAFE_NAME_PATTERN,
        description="BodySlide preset group the conflict belongs to.",
    )
    # ``key`` y ``outfit`` sin tope de largo: los declara el catálogo y la única validación canónica
    # es ``_validar_ganador`` (no vacío, sin control); un tope acá rechazaría lo que la GUI acepta.
    key: str = pydantic.Field(
        min_length=1,
        description="Conflicting output key the operator resolved (lowercase OutputPath\\\\OutputFile).",
    )
    outfit: str = pydantic.Field(
        min_length=1,
        description="Exact name of the outfit the operator chose as winner for that key.",
    )


class BodySlidePresetParams(pydantic.BaseModel):
    """Parameters for the ``save_bodyslide_preset`` tool (BodySlide PR 4a, D-I)."""

    model_config = pydantic.ConfigDict(strict=True)

    group: str = pydantic.Field(
        min_length=1,
        max_length=128,
        pattern=_SAFE_NAME_PATTERN,
        description="BodySlide preset group the operator chose a preset for.",
    )
    preset: str = pydantic.Field(
        min_length=1,
        max_length=128,
        pattern=_SAFE_NAME_PATTERN,
        description="Exact name of the preset the operator chose for that group.",
    )


class SinParametrosGrass(pydantic.BaseModel):
    """Sólo el perfil de la sesión. El cliente no elige rutas, plugins ni permisos."""

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")


class GenerarGrassParams(SinParametrosGrass):
    """La selección de mundos la resuelve xEdit para el perfil efectivo."""

    mode: Literal["new", "resume", "rebuild"] = "new"
    rebuild_approval: Literal["REBUILD"] | None = pydantic.Field(
        default=None, description="Only repeat REBUILD when the operator explicitly requested replacing the cache."
    )

    @pydantic.model_validator(mode="after")
    def _confirmar_reconstruccion(self) -> GenerarGrassParams:
        if (self.mode == "rebuild") != (self.rebuild_approval == "REBUILD"):
            raise ValueError("Sólo reconstruir desde cero exige escribir REBUILD.")
        return self


class SynthesisStatusParams(pydantic.BaseModel):
    """Continuación opcional sobre los cambios de activación de una corrida concreta."""

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    trabajo_id: str | None = pydantic.Field(
        default=None, min_length=1, max_length=128, description="Use the same trabajo_id for every page."
    )
    desde_cambio: int = pydantic.Field(default=0, ge=0, description="Use siguiente_cambio to continue.")
    desde_caracter: int = pydantic.Field(
        default=0, ge=0, description="Use siguiente_caracter only to continue a fragmento_cambio."
    )


class RunSynthesisParams(pydantic.BaseModel):
    """Parámetros del tool LLM ``run_synthesis`` (PR-4b1, ADR 0019 §2.6).

    Los mismos que acepta la strategy del dispatcher de la GUI (``execute_synthesis_pipeline``), y
    nada más (``extra="forbid"``): el agente no puede pasarle a la corrida un campo que la GUI no
    tenga.
    """

    model_config = pydantic.ConfigDict(strict=True, extra="forbid")

    patcher_ids: list[str] | None = pydantic.Field(
        default=None,
        min_length=1,
        max_length=64,
        description=("Synthesis patcher ids to run. Omit to run the patchers enabled in the pipeline settings."),
    )
    create_snapshot: bool = pydantic.Field(
        default=True,
        description="Protect pre-existing outputs before the run (Synthesis transactional rollback).",
    )

    @field_validator("patcher_ids")
    @classmethod
    def _ids_seguros(cls, v: list[str] | None) -> list[str] | None:
        """Cada id con el vocabulario seguro de nombres del registry (sin separadores ni ``..``)."""
        if v is None:
            return v
        for patcher_id in v:
            if not (1 <= len(patcher_id) <= 128) or not re.fullmatch(_SAFE_NAME_PATTERN, patcher_id):
                raise ValueError(f"patcher_id inválido: {patcher_id!r}")
            if patcher_id.strip(" .") != patcher_id or ".." in patcher_id:
                raise ValueError(f"patcher_id inválido: {patcher_id!r}")
        return v


class UninstallModParams(pydantic.BaseModel):
    """Parameters for the ``uninstall_mod`` tool."""

    model_config = pydantic.ConfigDict(strict=True)

    mod_name: str = pydantic.Field(min_length=1, max_length=256, pattern=r"^[a-zA-Z0-9_. \-'%()\[\]]+$")


class RestoreModParams(UninstallModParams):
    """Parameters for the ``restore_mod`` tool: el mismo nombre que aceptó ``uninstall_mod``."""


__all__ = [
    "RunSynthesisParams",
    "SynthesisStatusParams",
    "AdmitirPluginNativoParams",
    "AnalyzeConflictsParams",
    "AuditarPluginNativoParams",
    "BodySlideBatchParams",
    "BodySlidePresetParams",
    "DownloadModParams",
    "GenerateBashedPatchParams",
    "InstallFromArchiveParams",
    "InstallModParams",
    "PreviewInstallerParams",
    "ResolveFomodParams",
    "RestoreModParams",
    "SearchModParams",
    "SearchNexusParams",
    "SetupToolsParams",
    "TIMEOUT_MAXIMO_LLM",
    "ToggleModParams",
    "UninstallModParams",
    "XEditAnalysisParams",
    "_clean_schema",
]
