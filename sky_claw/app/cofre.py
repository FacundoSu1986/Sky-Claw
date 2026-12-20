"""Estado y acciones de la tarjeta de Skyrim desde el contexto de la aplicación."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from sky_claw.app.comms.golden_master_hitl import (
    EntregaPresentacionError,
    ObjetivoTransicionGoldenMaster,
    resolver_objetivo_golden_master_desde_config,
)
from sky_claw.local.frozen_runtime.autorizacion_hitl_transicion import (
    EstadoDurable,
    _leer_skyrim_path_persistido,
    derivar_evidencia_transicion,
    diagnosticar_estado_durable,
)
from sky_claw.local.frozen_runtime.binder_preflight import BinderTransitionPolicy
from sky_claw.local.frozen_runtime.clones import cargar_runtime_clone_record, verificar_runtime_clone
from sky_claw.local.frozen_runtime.discovery import discover_managed_source
from sky_claw.local.frozen_runtime.effective_runtime import (
    assess_effective_runtime,
    desired_runtime_from_storage,
    leer_game_path_de_mo2,
)
from sky_claw.local.frozen_runtime.errors import FrozenRuntimeError
from sky_claw.local.frozen_runtime.provisioning import verificar_runtime_setup
from sky_claw.local.frozen_runtime.storage_models import GenerationVerificationState, RuntimeCloneLifecycle
from sky_claw.local.runtime_vault.runtime_observation import RuntimeObservationError, observe_runtime_identity_from_root

if TYPE_CHECKING:
    from sky_claw.app.comms.golden_master_hitl import CoordinadorTelegramGoldenMaster
    from sky_claw.local.frozen_runtime.cofre_preparacion import CofrePreparacion

logger = logging.getLogger(__name__)

_PASOS = {
    "A1": "Registrar la versión que vas a guardar",
    "A2": "Reservar el espacio del cofre",
    "A3": "Comprobar tu copia de Skyrim con SKSE",
    "A4a": "Guardar la versión en el cofre",
    "A4b": "Preparar el arranque desde el cofre",
}
_ESTADO_SIN_CONFIG = "Cofre sin configurar"
_SIN_TELEGRAM = "Conectá Telegram y configurá al propietario para aprobar los cambios."


@dataclass(frozen=True, slots=True)
class EstadoCofre:
    estado: str
    version_cofre: str | None = None
    ruta_mo2: str | None = None
    version_steam: str | None = None
    steam_actualizado: bool | None = None
    acciones: tuple[str, ...] = ()
    detalle: str = ""
    puede_configurar: bool = False
    ruta_copia: str | None = None


def resolver_preparacion_cofre(objetivo: ObjetivoTransicionGoldenMaster | None) -> CofrePreparacion | None:
    if objetivo is None or not (
        objetivo.stock_reference_file
        and objetivo.clone_parent
        and objetivo.stock_source_root
        and objetivo.managed_source_root
        and objetivo.approved_stock_reference_digest_file
        and objetivo.approved_stock_reference_digest is None
    ):
        return None

    from sky_claw.local.frozen_runtime.cofre_preparacion import CofrePreparacion

    return CofrePreparacion(
        storage_root=objetivo.storage_root,
        stock_source_root=objetivo.stock_source_root,
        managed_source_root=objetivo.managed_source_root,
        clone_parent=objetivo.clone_parent,
        clone_id=objetivo.clone_id,
        stock_reference_file=objetivo.stock_reference_file,
        approved_stock_reference_digest_file=objetivo.approved_stock_reference_digest_file,
    )


class ConfiguracionCofreError(FrozenRuntimeError):
    """La tarjeta puede mostrar el campo que el usuario necesita corregir."""


def _opciones_del_cofre(
    copia_skyrim: str,
    carpeta_cofre: str,
    carpeta_arranque: str,
    carpeta_steam: str,
    instancia_mo2: str,
) -> dict[str, str]:
    copia, cofre, arranque, steam, mo2 = (
        Path(ruta.strip()) for ruta in (copia_skyrim, carpeta_cofre, carpeta_arranque, carpeta_steam, instancia_mo2)
    )
    if any(not ruta.is_absolute() or not ruta.is_dir() for ruta in (copia, cofre, arranque, steam, mo2)):
        raise ConfiguracionCofreError("Elegí carpetas existentes con su ruta completa.")
    if any(cofre.iterdir()) or any(arranque.iterdir()) or cofre == arranque:
        raise ConfiguracionCofreError("Elegí dos carpetas vacías y distintas para guardar el cofre y arrancar Skyrim.")
    if discover_managed_source(explicit_root=steam).source is None:
        raise ConfiguracionCofreError("No encontramos la instalación de Skyrim de Steam en esa carpeta.")
    ruta_mo2 = leer_game_path_de_mo2(mo2 / "modorganizer.ini").path
    if not ruta_mo2 or not Path(ruta_mo2).is_absolute():
        raise ConfiguracionCofreError("Elegí la carpeta de la instancia de MO2 que ya usa Skyrim.")
    origen = Path(ruta_mo2).resolve()
    if (
        not origen.is_dir()
        or origen.is_relative_to(steam.resolve())
        or any(parte.casefold() == "steamapps" for parte in origen.parts)
    ):
        raise ConfiguracionCofreError(
            "Elegí una instancia de MO2 que arranque Skyrim desde una carpeta existente y separada de Steam."
        )
    if origen == copia.resolve():
        raise ConfiguracionCofreError("Indicá una copia de Skyrim con SKSE distinta de la carpeta que usa MO2.")

    opciones = {
        "storage_root": str(cofre / "versiones"),
        "stock_source_root": str(copia),
        "managed_source_root": str(steam),
        "mo2_instance_dir": str(mo2),
        "clone_parent": str(arranque),
        "clone_id": "skyrim-protegido",
        "stock_reference_file": str(cofre / "referencia.json"),
        "approved_stock_reference_digest_file": str(cofre / "referencia.aprobada"),
        "transition_policy": BinderTransitionPolicy.STOCK_INDEPENDENT_TRANSITION.value,
        "outgoing_manual_runtime_root": ruta_mo2,
    }
    preparacion = resolver_preparacion_cofre(resolver_objetivo_golden_master_desde_config({"golden_master": opciones}))
    if preparacion is None:
        raise ConfiguracionCofreError("No pudimos comprobar las ubicaciones del cofre.")
    preparacion.validar_configuracion()
    return opciones


def _version_steam(objetivo: ObjetivoTransicionGoldenMaster) -> str | None:
    if os.environ.get("SKYCLAW_ISOLATED") == "1" and objetivo.managed_source_root is None:
        return None
    try:
        descubrimiento = discover_managed_source(explicit_root=objetivo.managed_source_root)
        if descubrimiento.source is None:
            return None
        instalada = observe_runtime_identity_from_root(
            descubrimiento.source.root, expected_game_key=descubrimiento.source.game_key
        )
        return instalada.runtime_identity.game_version or None
    except (FrozenRuntimeError, RuntimeObservationError, OSError):
        return None


def _version_copia_verificada(objetivo: ObjetivoTransicionGoldenMaster, identificador: str) -> str | None:
    registro = cargar_runtime_clone_record(objetivo.storage_root, identificador)
    if registro is None or registro.lifecycle is not RuntimeCloneLifecycle.PROVISIONED:
        return None
    setup = verificar_runtime_setup(Path(registro.root_path))
    if setup.setup_id != registro.verified_runtime_setup_id:
        return None
    verificacion = verificar_runtime_clone(
        objetivo.storage_root, identificador, managed_source_root=objetivo.managed_source_root
    )
    if verificacion.state is not GenerationVerificationState.VALID:
        return None
    return setup.runtime_identity.game_version or None


def _steam_avanzo(version_steam: str | None, version_cofre: str | None) -> bool | None:
    if not version_steam or not version_cofre:
        return None
    try:
        steam = tuple(int(parte) for parte in version_steam.split("."))
        cofre = tuple(int(parte) for parte in version_cofre.split("."))
    except ValueError:
        return None
    ancho = max(len(steam), len(cofre))
    steam = steam + (0,) * (ancho - len(steam))
    cofre = cofre + (0,) * (ancho - len(cofre))
    return steam > cofre if steam >= cofre else None


def _estado_en_disco(
    objetivo: ObjetivoTransicionGoldenMaster,
    preparacion: CofrePreparacion | None,
) -> EstadoCofre:
    ruta = leer_game_path_de_mo2(objetivo.mo2_instance_dir / "modorganizer.ini").path
    estado = EstadoCofre("Cofre por preparar", ruta_mo2=ruta, version_steam=_version_steam(objetivo))
    diagnostico = diagnosticar_estado_durable(objetivo.storage_root)
    match diagnostico.estado:
        case EstadoDurable.PENDIENTE_RECUPERABLE:
            acciones = ("completar",) if diagnostico.transicion_en_curso else ()
            return replace(
                estado,
                estado="Sellado interrumpido",
                acciones=acciones,
                detalle="Hay cambios a medio aplicar. Revisá la recuperación antes de volver a sellar.",
            )
        case EstadoDurable.REANUDABLE:
            return replace(
                estado,
                estado="Sellado interrumpido",
                acciones=("reanudar",),
                detalle="El cofre conserva la aprobación anterior. Podés reanudar el sellado.",
            )
        case EstadoDurable.LIMPIO:
            pass
        case _:
            return replace(
                estado,
                estado="El cofre necesita revisión",
                detalle="No se pudo confirmar cómo terminó el último cambio.",
            )

    deseado = desired_runtime_from_storage(objetivo.storage_root)
    version_guardada = _version_copia_verificada(objetivo, deseado.clone_id) if deseado.clone_id else None
    if version_guardada:
        ruta_configurada = _leer_skyrim_path_persistido(objetivo.config_path)
        efectivo = assess_effective_runtime(
            mo2_instance_dir=objetivo.mo2_instance_dir,
            desired=deseado,
            config_skyrim_path=ruta_configurada,
            managed_source_root=objetivo.managed_source_root,
            environ=objetivo.environ,
            probes=objetivo.probes,
        )
        ruta_efectiva = efectivo.effective_path or ruta
        sellado = ruta_configurada is not None and efectivo.authorizes_activation
        estado = replace(
            estado,
            estado="Cofre sellado" if sellado else "Copia guardada, arranque sin confirmar",
            ruta_mo2=ruta_efectiva,
            ruta_copia=str(deseado.clone_root) if deseado.clone_root else None,
            version_cofre=version_guardada,
            steam_actualizado=_steam_avanzo(estado.version_steam, version_guardada),
            acciones=("abrir",),
            detalle="" if sellado else "Revisá desde dónde arranca Skyrim en MO2.",
        )

    if deseado.clone_id != objetivo.clone_id:
        version_candidata = _version_copia_verificada(objetivo, objetivo.clone_id)
        if version_candidata:
            return replace(
                estado,
                estado=estado.estado if version_guardada else "Cofre listo para sellar",
                version_cofre=version_guardada or version_candidata,
                steam_actualizado=_steam_avanzo(estado.version_steam, version_guardada or version_candidata),
                acciones=(*estado.acciones, "sellar"),
                detalle=f"Skyrim {version_candidata} está listo. Sellá el cofre para que MO2 arranque desde ahí.",
            )

    paso = preparacion.siguiente_paso() if preparacion and deseado.clone_id != objetivo.clone_id else None
    if paso:
        return replace(
            estado,
            acciones=(*estado.acciones, "preparar"),
            detalle=f"{_PASOS[paso]}. Aprobá cada paso desde tu chat privado de Telegram.",
        )
    if deseado.clone_id and not version_guardada:
        return replace(estado, estado="La copia necesita revisión", detalle="No se pudo verificar la copia guardada.")
    if not version_guardada:
        return replace(estado, detalle="Indicá dónde está tu copia de Skyrim con SKSE y dónde querés guardar el cofre.")
    return estado


class ControladorCofre:
    """La tarjeta consulta el disco e inicia solicitudes en el coordinador de Telegram del contexto."""

    def __init__(
        self,
        objetivo: Callable[[], ObjetivoTransicionGoldenMaster | None],
        coordinador: Callable[[], CoordinadorTelegramGoldenMaster | None],
        preparacion: Callable[[], CofrePreparacion | None] | None = None,
        *,
        configurar: Callable[[dict[str, str]], Awaitable[None]] | None = None,
    ) -> None:
        self._objetivo = objetivo
        self._coordinador = coordinador
        self._preparacion = preparacion or (lambda: resolver_preparacion_cofre(self._objetivo()))
        self._guardar_configuracion = configurar
        self._configuracion_lock = asyncio.Lock()

    async def estado(self) -> EstadoCofre:
        objetivo = self._objetivo()
        if objetivo is None:
            return EstadoCofre(
                _ESTADO_SIN_CONFIG,
                detalle="Elegí dónde está tu copia de Skyrim y dónde querés guardarla.",
                puede_configurar=self._guardar_configuracion is not None,
            )
        try:
            estado = await asyncio.to_thread(_estado_en_disco, objetivo, self._preparacion())
        except (FrozenRuntimeError, OSError):
            logger.info("No se pudo comprobar el estado del cofre", exc_info=True)
            return EstadoCofre("El cofre necesita revisión", detalle="No se pudo comprobar la copia en disco.")

        coordinador = self._coordinador()
        if estado.acciones and (coordinador is None or not coordinador.cofre_disponible):
            return replace(estado, acciones=tuple(a for a in estado.acciones if a == "abrir"), detalle=_SIN_TELEGRAM)
        if coordinador and coordinador.tiene_solicitud_abierta:
            return replace(
                estado,
                acciones=tuple(a for a in estado.acciones if a == "abrir"),
                detalle=(
                    "Hay una solicitud abierta. Revisá tu chat privado de Telegram. "
                    "Si borraste el mensaje, mandá /gm_cancelar en ese chat."
                ),
            )
        return estado

    async def configurar(
        self,
        *,
        copia_skyrim: str,
        carpeta_cofre: str,
        carpeta_arranque: str,
        carpeta_steam: str,
        instancia_mo2: str,
    ) -> str:
        async with self._configuracion_lock:
            if self._objetivo() is not None or self._guardar_configuracion is None:
                return "El cofre ya está configurado. Actualizá su estado."
            try:
                opciones = await asyncio.to_thread(
                    _opciones_del_cofre, copia_skyrim, carpeta_cofre, carpeta_arranque, carpeta_steam, instancia_mo2
                )
                await self._guardar_configuracion(opciones)
            except ConfiguracionCofreError as exc:
                return str(exc)
            except (FrozenRuntimeError, OSError, ValueError, RuntimeError):
                logger.info("No se pudo guardar la configuración del cofre", exc_info=True)
                return "No se pudieron guardar las ubicaciones. Revisá las carpetas elegidas y sus permisos."
        return "Ubicaciones guardadas. Ya podés preparar el cofre."

    async def solicitar(self, accion: str) -> str:
        estado = await self.estado()
        if accion not in estado.acciones:
            return "Esta acción no está disponible. Actualizá el estado del cofre."
        if accion == "abrir":
            return "La copia sigue guardada. Podés revisar su versión y la ruta de arranque en esta tarjeta."

        objetivo = self._objetivo()
        coordinador = self._coordinador()
        if objetivo is None or coordinador is None or not coordinador.cofre_disponible:
            return _SIN_TELEGRAM

        try:
            if accion == "preparar":
                preparacion = self._preparacion()
                paso = await asyncio.to_thread(preparacion.siguiente_paso) if preparacion else None
                if paso is None or preparacion is None:
                    return "La preparación cambió. Actualizá el estado del cofre."

                from sky_claw.app.comms.golden_master_hitl import PropuestaCofre

                propuesta = await asyncio.to_thread(preparacion.proponer, paso)
                if self._objetivo() != objetivo or self._coordinador() is not coordinador:
                    return "La configuración cambió. Actualizá el estado del cofre."
                return await coordinador.solicitar_desde_cofre(
                    "preparar",
                    propuesta=PropuestaCofre(_PASOS[paso], propuesta.resumen, partial(preparacion.ejecutar, propuesta)),
                )
            if accion == "sellar":
                await asyncio.to_thread(derivar_evidencia_transicion, **objetivo.to_sesion_kwargs())
                if self._objetivo() != objetivo or self._coordinador() is not coordinador:
                    return "La configuración cambió. Actualizá el estado del cofre."
            return await coordinador.solicitar_desde_cofre(accion)
        except EntregaPresentacionError as exc:
            return str(exc)
        except (FrozenRuntimeError, OSError):
            logger.info("No se pudo iniciar la acción del cofre %r", accion, exc_info=True)
            return "No se pudo comprobar que el cofre esté listo. Revisá la copia y cerrá MO2 y Skyrim."
