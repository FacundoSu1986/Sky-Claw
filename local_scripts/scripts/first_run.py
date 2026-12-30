import asyncio
import getpass
import pathlib
import sys
import warnings

# Add parent directory to path to import sky_claw
sys.path.append(str(pathlib.Path(__file__).parent.parent))

from sky_claw.app.agent.providers import (
    AnthropicProvider,
    DeepSeekProvider,
    LLMProvider,
    OpenAIProvider,
)
from sky_claw.app.comms.frontend_bridge import VALID_PROVIDERS
from sky_claw.config import Config, clave_generica_es_de
from sky_claw.local.auto_detect import AutoDetector, juego_declarado_por_la_instancia_mo2_async


def _mask_secret(secret: str) -> str:
    """Return a masked preview of *secret* so it is never echoed in clear text.

    Shows only the last 4 characters (e.g. ``****abcd``) so the operator can
    recognise a previously-saved key without exposing it in the terminal
    prompt or scrollback. Empty/short values render as ``****`` or ``""``.
    """
    if not secret:
        return ""
    return f"****{secret[-4:]}" if len(secret) > 4 else "****"


def _prompt_for_secret(label: str, saved: str) -> str:
    """Lee sin eco y conserva el valor guardado cuando se pulsa Enter."""
    with warnings.catch_warnings():
        # getpass advierte antes de caer a una lectura con eco. Abortar ahí
        # evita que una terminal sin control de eco exponga el valor nuevo.
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(f"{label} [{_mask_secret(saved)}]: ").strip() or saved


def _pedir_clave_llm(nombre: str, proveedor: str, config: Config) -> str:
    """Pide la clave hasta tener una: sin ella el chat no responde.

    Enter conserva la clave guardada de ese proveedor. La genérica solo se ofrece si el proveedor no cambia: la de
    otro no sirve y no hay que mandársela.
    """
    guardada = getattr(config, f"{proveedor}_api_key")
    if not guardada and clave_generica_es_de(proveedor, config.llm_provider):
        guardada = config.llm_api_key
    while True:
        clave = _prompt_for_secret(f"API Key para {nombre}", guardada)
        if clave:
            return clave
        print(f"Falta la API key de {nombre}: sin ella el chat no funciona. Pegala o salí sin guardar con Ctrl+C.")


def _preguntar_proveedor(guardado: object) -> str:
    """Valida también el proveedor guardado cuando se pulsa Enter."""
    # P6 (docs/pending_ooda_status.md): el gateway de red todavía bloquea localhost.
    disponibles = VALID_PROVIDERS - {"ollama"}
    opciones = "/".join(sorted(disponibles))
    anterior = guardado.strip().lower() if isinstance(guardado, str) else ""
    sugerencia = f" [{anterior}]" if anterior in disponibles else ""
    while True:
        provider = input(f"Proveedor de LLM ({opciones}){sugerencia}: ").strip().lower() or anterior
        if provider in disponibles:
            return provider
        elif provider == "ollama":
            print("AVISO: Ollama todavía no funciona en Sky-Claw (el gateway de red bloquea localhost). Elegí otro.")
        else:
            print("Proveedor no válido. Elegí una de las opciones.")


def _preguntar_modelo(proveedor: type[LLMProvider], guardado: str) -> str:
    """Pregunta el modelo. Enter conserva el que el usuario eligió o deja el campo vacío.

    Vacío significa «el predeterminado de Sky-Claw». Guardar su nombre lo congelaría, y el usuario seguiría
    pidiendo ese modelo después de que el proveedor lo cierre.
    """
    elegido = "" if guardado in proveedor.MODELOS_ANTERIORES else guardado
    return input(f"Modelo [{elegido or proveedor.DEFAULT_MODEL}]: ").strip() or elegido


def _validate_path(value: str, *, label: str, require_file: str | None = None) -> tuple[bool, str]:
    """Audit L-1 validation helper for filesystem paths in the wizard.

    Returns ``(True, "")`` when the path is acceptable, ``(False, reason)``
    when it is not.  ``reason`` is a one-line message safe to print on the
    terminal — it names ``label`` and (where relevant) the expected file so
    the user knows what to fix.

    Args:
        value: The path string the user entered.
        label: Human-readable name (e.g. ``"MO2 Root"``) used in error
            messages so the prompt that failed is unambiguous.
        require_file: Optional filename that must exist directly under the
            path (e.g. ``"ModOrganizer.exe"``).  When the directory exists
            but the file is missing, returns ``(False, ...)`` mentioning the
            filename so the operator can recognise the mistake immediately.
    """
    if not value:
        return False, f"La ruta de {label} está vacía."
    candidate = pathlib.Path(value)
    if not candidate.exists():
        return False, f"La ruta de {label} no existe: {value}"
    if not candidate.is_dir():
        return False, f"La ruta de {label} no es un directorio: {value}"
    if require_file is not None and not (candidate / require_file).exists():
        return (
            False,
            f"En {label} no se encontró {require_file} bajo {value}.",
        )
    return True, ""


def _prompt_for_validated_path(
    label: str,
    default: str,
    *,
    require_file: str | None = None,
) -> str:
    """Interactive wrapper around ``_validate_path`` that re-prompts on failure.

    For a *missing-but-otherwise-shaped* path (directory doesn't exist yet,
    or expected ``require_file`` is absent), the user is asked once whether
    to confirm continuing anyway — useful for first-time installs where the
    folder will be created later.

    Empty input is **never** bypassable: an empty value cannot represent a
    valid first-install target, so the helper re-prompts unconditionally.
    This honors the audit L-1 contract that an unset path must not be
    silently persisted (Copilot review on PR #157).
    """
    while True:
        raw = input(f"Ruta de {label} [{default}]: ").strip() or default
        ok, reason = _validate_path(raw, label=label, require_file=require_file)
        if ok:
            return raw
        print(f"  ⚠️  {reason}")
        if not raw:
            # Empty input is non-bypassable: there is nothing to confirm.
            continue
        if input(f"  ¿Continuar igualmente con {raw!r}? [s/N]: ").strip().lower() == "s":
            return raw


async def first_run_wizard() -> None:
    print("\n" + "=" * 40)
    print("      Sky-Claw: Asistente de Configuracion")
    print("=" * 40 + "\n")

    config = Config()

    print("[1/3] LLM y API Keys")
    provider = _preguntar_proveedor(config.llm_provider)

    if provider == "openai":
        api_key = _pedir_clave_llm("OpenAI", provider, config)
        model = _preguntar_modelo(OpenAIProvider, config.openai_model)
    elif provider == "deepseek":
        api_key = _pedir_clave_llm("DeepSeek", provider, config)
        model = _preguntar_modelo(DeepSeekProvider, config.deepseek_model)
    elif provider == "anthropic":
        api_key = _pedir_clave_llm("Anthropic", provider, config)
        model = _preguntar_modelo(AnthropicProvider, config.anthropic_model)
    else:
        raise ValueError("El asistente no tiene configurado este proveedor de LLM.")

    nexus_key = _prompt_for_secret("API Key de Nexus Mods (opcional)", config.nexus_api_key)

    print("\n[2/3] Rutas del Sistema")
    print("Escaneando rutas comunes...")
    detected = await AutoDetector.detect_all()

    mo2_default = detected.get("mo2_root", config.mo2_root)
    # Audit L-1: validate user-entered paths before saving so a typo
    # surfaces here rather than during the first real tool run.
    mo2_root = _prompt_for_validated_path("MO2 Root", mo2_default, require_file="ModOrganizer.exe")
    # El juego que lanza la instancia MO2 elegida manda sobre el que encuentre la autodetección: si no, el
    # operador que acepta el default termina con el Skyrim de Steam y MO2 con otro (rig 2026-12-07, P4).
    juego_de_mo2 = await juego_declarado_por_la_instancia_mo2_async(pathlib.Path(mo2_root))
    skyrim_default = str(juego_de_mo2) if juego_de_mo2 is not None else detected.get("skyrim_path", config.skyrim_path)
    skyrim_path = _prompt_for_validated_path("Skyrim", skyrim_default)

    print("\n[3/3] Telegram (Opcional)")
    bot_token = _prompt_for_secret("Telegram Bot Token", config.telegram_bot_token)
    chat_id = input(f"Telegram Chat ID [{config.telegram_chat_id}]: ").strip() or config.telegram_chat_id

    # Update config data
    # Si la clave global quedara en el archivo, el próximo arranque la copiaría al campo vacío del proveedor recién
    # elegido (Config._migrate_llm_model), que recibiría el modelo de otro. Config ya la pasó al campo del proveedor
    # anterior, pero solo en memoria: reasignarlo hace que también se guarde.
    campo_anterior = f"{config.llm_provider}_model".lower()
    if config._data.pop("llm_model", None) and campo_anterior in config._data:
        config._data[campo_anterior] = config._data[campo_anterior]
    config._data["llm_provider"] = provider
    # Provider-scoped: store the model under the active provider's slot, not the
    # legacy global llm_model (which would leak across provider switches).
    config._data[f"{provider}_model"] = model

    if provider == "openai":
        config._data["openai_api_key"] = api_key
    elif provider == "deepseek":
        config._data["deepseek_api_key"] = api_key
    elif provider == "anthropic":
        config._data["anthropic_api_key"] = api_key

    if nexus_key:
        config._data["nexus_api_key"] = nexus_key
    config._data["mo2_root"] = mo2_root
    config._data["skyrim_path"] = skyrim_path
    if bot_token:
        config._data["telegram_bot_token"] = bot_token
    if chat_id:
        config._data["telegram_chat_id"] = chat_id
    config._data["first_run"] = False

    # Save
    config.save()
    print("\n" + "=" * 40)
    print("Configuracion guardada en: " + str(config._config_path))
    print("Ya podes iniciar Sky-Claw!")
    print("=" * 40 + "\n")


if __name__ == "__main__":
    try:
        asyncio.run(first_run_wizard())
    except getpass.GetPassWarning:
        sys.exit("No se puede ocultar la entrada de credenciales en esta terminal. Abrí una terminal interactiva.")
    except KeyboardInterrupt:
        sys.exit("\nConfiguración cancelada.")
