"""Estado y acciones de la tarjeta de Skyrim desde el contexto de la aplicación."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from sky_claw.app.comms.golden_master_hitl import (
    EntregaPresentacionError,
    ObjetivoTransicionGoldenMaster,
    _EjecutorDaemonUnico,
    resolver_objetivo_golden_master_desde_config,
)
from sky_claw.local.frozen_runtime.autorizacion_hitl_transicion import (
    EstadoDurable,
    _leer_skyrim_path_persistido,
    derivar_evidencia_transicion,
    diagnosticar_estado_durable,
)
from sky_claw.local.frozen_runtime.binder_preflight import BinderTransitionPolicy, _contiene_alias_83
from sky_claw.local.frozen_runtime.clones import cargar_runtime_clone_record, verificar_runtime_clone
from sky_claw.local.frozen_runtime.discovery import discover_managed_source
from sky_claw.local.frozen_runtime.effective_runtime import (
    assess_effective_runtime,
    desired_runtime_from_storage,
    leer_game_path_de_mo2,
    probe_mo2_instance_identity,
)
from sky_claw.local.frozen_runtime.errors import FrozenRuntimeError, RuntimeSetupError
from sky_claw.local.frozen_runtime.independence import descripcion_de_enlace
from sky_claw.local.frozen_runtime.provisioning import verificar_runtime_setup
from sky_claw.local.frozen_runtime.storage_models import GenerationVerificationState, RuntimeCloneLifecycle
from sky_claw.local.runtime_vault.inventory import MemoriaDeLecturas, lecturas_compartidas
from sky_claw.local.runtime_vault.runtime_observation import RuntimeObservationError, observe_runtime_identity_from_root

if TYPE_CHECKING:
    from sky_claw.app.comms.golden_master_hitl import CoordinadorTelegramGoldenMaster
    from sky_claw.local.frozen_runtime.cofre_preparacion import CofrePreparacion

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_PASOS = {
    "A1": "Registrar la versión que vas a guardar",
    "A2": "Reservar el espacio del cofre",
    "A3": "Comprobar tu copia de Skyrim con SKSE",
    "A4a": "Guardar la versión en el cofre",
    "A4b": "Preparar el arranque desde el cofre",
}
_ESTADO_SIN_CONFIG = "Cofre sin configurar"
_SIN_TELEGRAM = "Conectá Telegram y configurá al propietario para aprobar los cambios."
_COPIA_CON_CAMBIOS = "La copia necesita revisión"
#: No cambian nada en disco: no necesitan Telegram ni esperan a una solicitud abierta.
_ACCIONES_DE_LECTURA = ("abrir", "verificar")
_TRABAJO_DE_LECTURA = "Se está revisando el cofre. Puede tardar varios minutos."
_TRABAJO_APROBADO = (
    "Sky-Claw está trabajando en el cofre. Puede tardar varios minutos: no lo cierres hasta que termine."
)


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
    revision: str = ""
    #: Hay un paso en marcha o esperando respuesta: la tarjeta vuelve a consultar sola.
    en_curso: bool = False
    aviso: str = ""


@dataclass(frozen=True, slots=True)
class _Revision:
    """Resultado de la última relectura completa que se pidió en esta sesión."""

    clone_id: str
    intacta: bool
    momento: str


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
    if any(map(_contiene_alias_83, (copia, cofre, arranque, steam, mo2))):
        raise ConfiguracionCofreError("Escribí las carpetas con su nombre completo, sin abreviaturas como «CARPET~1».")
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
            "Ese MO2 arranca Skyrim desde Steam o desde una carpeta que no existe. Por ahora el cofre necesita "
            "un MO2 que ya use una carpeta separada de Steam."
        )
    # El sellado exige lo mismo. Comprobarlo recién ahí llega después de copiar Skyrim dos veces.
    if not probe_mo2_instance_identity(mo2).is_active:
        raise ConfiguracionCofreError(
            "Esa carpeta no es la instancia global que MO2 tiene activa. Abrí esa instancia en MO2, cerralo y volvé a "
            "intentarlo. Por ahora el cofre no admite un MO2 portable."
        )
    # Se guarda la ruta tal como está en MO2, y así la va a mirar el sellado.
    if (
        _contiene_alias_83(ruta_mo2)
        or descripcion_de_enlace(Path(ruta_mo2)) is not None
        or not (origen / "SkyrimSE.exe").is_file()
    ):
        raise ConfiguracionCofreError(
            "La carpeta del Skyrim que usa MO2 tiene que ser la real, con su nombre completo y su SkyrimSE.exe. "
            "Corregila en los ajustes de MO2 y volvé a intentarlo."
        )
    if any(
        origen.is_relative_to(otra) or otra.is_relative_to(origen)
        for otra in (ruta.resolve() for ruta in (copia, cofre, arranque, mo2))
    ):
        raise ConfiguracionCofreError(
            "Elegí carpetas separadas del Skyrim que usa MO2: ni la misma, ni una dentro de la otra."
        )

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


def _version_copia(objetivo: ObjetivoTransicionGoldenMaster, identificador: str) -> str | None:
    """Versión de una copia terminada, o ``None`` si todavía no terminó de armarse.

    Lanza ``RuntimeSetupError`` si perdió el ejecutable o el SKSE que se verificaron. No relee el
    resto del juego: la tarjeta la consulta cada vez que se dibuja el Panel.
    """
    registro = cargar_runtime_clone_record(objetivo.storage_root, identificador)
    if registro is None or registro.lifecycle is not RuntimeCloneLifecycle.PROVISIONED:
        return None
    setup = verificar_runtime_setup(Path(registro.root_path))
    if setup.setup_id != registro.verified_runtime_setup_id:
        raise RuntimeSetupError("La copia para jugar no conserva el ejecutable o el SKSE que se verificaron.")
    return setup.runtime_identity.game_version or None


def _revisar_copia(objetivo: ObjetivoTransicionGoldenMaster) -> _Revision:
    """Relee la versión guardada completa y comprueba la copia para jugar. Tarda minutos."""
    deseado = desired_runtime_from_storage(objetivo.storage_root, verificar_contenido=False)
    identificador = deseado.clone_id or objetivo.clone_id
    try:
        intacta = _version_copia(objetivo, identificador) is not None
    except RuntimeSetupError:
        logger.info("La copia para jugar no conserva su ejecutable o su SKSE", exc_info=True)
        intacta = False
    if intacta:
        verificacion = verificar_runtime_clone(
            objetivo.storage_root, identificador, managed_source_root=objetivo.managed_source_root
        )
        if verificacion.state is GenerationVerificationState.INDETERMINATE:
            raise FrozenRuntimeError(verificacion.message)
        intacta = verificacion.state is GenerationVerificationState.VALID
        if not intacta:
            logger.warning("La revisión del cofre encontró diferencias: %s", verificacion.message)
    return _Revision(identificador, intacta, time.strftime("%d/%m a las %H:%M"))


def _comprobar_sellado(objetivo: ObjetivoTransicionGoldenMaster, lecturas: MemoriaDeLecturas) -> None:
    """Comprueba que se pueda sellar. «Ver solicitud» reusa estas *lecturas*; después del sí se relee todo."""
    with lecturas_compartidas(lecturas):
        derivar_evidencia_transicion(**objetivo.to_sesion_kwargs())


def _texto_revision(revision: _Revision | None, identificador: str) -> str:
    if revision is not None and revision.clone_id == identificador:
        return f"Cofre revisado completo el {revision.momento}."
    return "Cofre sin revisar en esta sesión. Verificarlo relee todo Skyrim y puede tardar varios minutos."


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


def _falta_escribir_rutas(objetivo: ObjetivoTransicionGoldenMaster, ruta_mo2: str | None) -> bool:
    """¿MO2 o Sky-Claw siguen apuntando al Skyrim anterior? Completar no escribe esas rutas: solo las revalida."""
    anterior = objetivo.outgoing_manual_runtime_root
    if anterior is None:
        return False
    return any(
        ruta is not None and os.path.normcase(os.path.normpath(ruta)) == os.path.normcase(os.path.normpath(anterior))
        for ruta in (ruta_mo2, _leer_skyrim_path_persistido(objetivo.config_path))
    )


def _estado_en_disco(
    objetivo: ObjetivoTransicionGoldenMaster,
    preparacion: CofrePreparacion | None,
    revision: _Revision | None = None,
) -> EstadoCofre:
    ruta = leer_game_path_de_mo2(objetivo.mo2_instance_dir / "modorganizer.ini").path
    estado = EstadoCofre("Cofre por preparar", ruta_mo2=ruta, version_steam=_version_steam(objetivo))
    diagnostico = diagnosticar_estado_durable(objetivo.storage_root)
    match diagnostico.estado:
        case EstadoDurable.PENDIENTE_RECUPERABLE:
            if _falta_escribir_rutas(objetivo, ruta):
                return replace(
                    estado,
                    estado="Sellado interrumpido",
                    detalle=(
                        "El sellado se cortó antes de cambiar desde dónde arranca Skyrim y no se puede completar desde "
                        "acá. Seguí la sección 12.6 del procedimiento P7, en la documentación de Sky-Claw."
                    ),
                )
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

    deseado = desired_runtime_from_storage(objetivo.storage_root, verificar_contenido=False)
    if revision is not None and not revision.intacta and revision.clone_id in (deseado.clone_id, objetivo.clone_id):
        return replace(
            estado,
            estado=_COPIA_CON_CAMBIOS,
            acciones=("verificar",),
            detalle="No selles ni uses esta copia hasta revisarla.",
            revision=f"La revisión del {revision.momento} encontró archivos distintos de los guardados.",
        )
    try:
        version_guardada = _version_copia(objetivo, deseado.clone_id) if deseado.clone_id else None
        version_candidata = (
            _version_copia(objetivo, objetivo.clone_id) if deseado.clone_id != objetivo.clone_id else None
        )
    except RuntimeSetupError:
        logger.info("La copia para jugar no conserva su ejecutable o su SKSE", exc_info=True)
        return replace(
            estado,
            estado=_COPIA_CON_CAMBIOS,
            acciones=("verificar",),
            detalle="La copia para jugar no conserva su ejecutable o su SKSE. No la selles ni la uses hasta revisarla.",
        )
    if deseado.clone_id and version_guardada:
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
            acciones=_ACCIONES_DE_LECTURA,
            revision=_texto_revision(revision, deseado.clone_id),
            detalle="" if sellado else "Revisá desde dónde arranca Skyrim en MO2.",
        )

    if version_candidata:
        return replace(
            estado,
            estado=estado.estado if version_guardada else "Cofre listo para sellar",
            version_cofre=version_guardada or version_candidata,
            steam_actualizado=_steam_avanzo(estado.version_steam, version_guardada or version_candidata),
            acciones=(*(estado.acciones or ("verificar",)), "sellar"),
            revision=estado.revision or _texto_revision(revision, objetivo.clone_id),
            detalle=f"Skyrim {version_candidata} está listo. Sellá el cofre para que MO2 arranque desde ahí.",
        )

    from sky_claw.local.frozen_runtime.cofre_preparacion import (
        CopiaEnCursoError,
        CopiaInterrumpidaError,
        RegistroInterrumpidoError,
    )

    try:
        paso = preparacion.siguiente_paso() if preparacion and deseado.clone_id != objetivo.clone_id else None
    except CopiaEnCursoError:
        return replace(
            estado,
            estado=estado.estado if version_guardada else "Copiando Skyrim",
            detalle="Puede tardar varios minutos. No cierres Sky-Claw hasta que termine.",
        )
    except CopiaInterrumpidaError as exc:
        return replace(
            estado,
            estado=estado.estado if version_guardada else "Copia interrumpida",
            detalle=(
                f"Una copia de Skyrim quedó a medias. Borrá esto y actualizá el estado para retomarla: "
                f"{' y '.join(map(str, exc.restos))}. Antes fijate que no hayas guardado nada tuyo ahí."
            ),
        )
    except RegistroInterrumpidoError as exc:
        return replace(
            estado,
            estado=estado.estado if version_guardada else "Registro incompleto",
            detalle=(
                f"Un registro del cofre quedó a medias. Actualizá el estado y, si el aviso sigue, mové este archivo "
                f"a otra carpeta para repetir el paso: {exc.ruta}"
            ),
        )
    if paso:
        return replace(
            estado,
            acciones=(*estado.acciones, "preparar"),
            detalle=f"{_PASOS[paso]}. Aprobá cada paso desde tu chat privado de Telegram.",
        )
    if deseado.clone_id and not version_guardada:
        return replace(estado, estado=_COPIA_CON_CAMBIOS, detalle="No se pudo verificar la copia guardada.")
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
        self._comprobaciones = _EjecutorDaemonUnico(thread_name="skyclaw-cofre")
        self._cupos_lectura = threading.BoundedSemaphore(8)
        self._revision: _Revision | None = None
        self._revisando = False
        self._comprobando = False

    async def _leer(self, trabajo: Callable[[], _T]) -> _T:
        """Una lectura por hilo descartable, sin cola detrás de un disco trabado."""
        ejecutor = _EjecutorDaemonUnico(thread_name="skyclaw-cofre-lectura")
        contexto = contextvars.copy_context()
        # La tarjeta se refresca sola. Acotar incluso los hilos cuya espera ya se canceló.
        if not self._cupos_lectura.acquire(blocking=False):
            raise OSError("Demasiadas lecturas del cofre pendientes.")
        try:
            futuro = ejecutor.submit(lambda: contexto.run(trabajo))
        except BaseException:
            self._cupos_lectura.release()
            raise
        finally:
            ejecutor.shutdown(wait=False)
        futuro.add_done_callback(lambda _: self._cupos_lectura.release())
        return await asyncio.wrap_future(futuro)

    async def _comprobar(self, trabajo: Callable[[], _T]) -> _T:
        """Corre una lectura de varios minutos sin que cerrar Sky-Claw tenga que esperarla."""
        self._comprobando = True
        try:
            return await asyncio.wrap_future(self._comprobaciones.submit(trabajo))
        finally:
            self._comprobando = False

    async def estado(self) -> EstadoCofre:
        objetivo = self._objetivo()
        if objetivo is None:
            return EstadoCofre(
                _ESTADO_SIN_CONFIG,
                detalle="Elegí dónde está tu copia de Skyrim y dónde querés guardarla.",
                puede_configurar=self._guardar_configuracion is not None,
            )
        try:
            while True:
                revision = self._revision
                estado = await self._leer(partial(_estado_en_disco, objetivo, self._preparacion(), revision))
                if self._revision is revision:
                    break  # Si una revisión terminó durante la lectura, lo leído ya no vale.
        except (FrozenRuntimeError, OSError):
            logger.info("No se pudo comprobar el estado del cofre", exc_info=True)
            return EstadoCofre("El cofre necesita revisión", detalle="No se pudo comprobar la copia en disco.")

        coordinador = self._coordinador()
        if coordinador and coordinador.desenlace_cofre:
            estado = replace(estado, aviso=coordinador.desenlace_cofre)
        abierta = coordinador is not None and coordinador.tiene_solicitud_abierta
        ocupado = _TRABAJO_DE_LECTURA if self._revisando or self._comprobando else ""
        if not ocupado and coordinador and coordinador.trabajando and not abierta:
            ocupado = _TRABAJO_APROBADO
        if ocupado:
            return replace(
                estado,
                acciones=tuple(a for a in estado.acciones if a == "abrir"),
                detalle=ocupado,
                en_curso=True,
            )
        lecturas = tuple(a for a in estado.acciones if a in _ACCIONES_DE_LECTURA)
        if estado.acciones and (coordinador is None or not coordinador.cofre_disponible):
            return replace(estado, acciones=lecturas, detalle=_SIN_TELEGRAM)
        if abierta:
            return replace(
                estado,
                en_curso=True,
                acciones=lecturas,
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
                opciones = await self._leer(
                    partial(
                        _opciones_del_cofre, copia_skyrim, carpeta_cofre, carpeta_arranque, carpeta_steam, instancia_mo2
                    )
                )
                await self._guardar_configuracion(opciones)
            except ConfiguracionCofreError as exc:
                return str(exc)
            except (FrozenRuntimeError, OSError, ValueError, RuntimeError):
                logger.info("No se pudo guardar la configuración del cofre", exc_info=True)
                return "No se pudieron guardar las ubicaciones. Revisá las carpetas elegidas y sus permisos."
        return "Ubicaciones guardadas. Ya podés preparar el cofre."

    async def _verificar(self, objetivo: ObjetivoTransicionGoldenMaster) -> str:
        if self._revisando:
            return "Ya se está revisando el cofre."
        self._revisando = True
        try:
            self._revision = await self._comprobar(partial(_revisar_copia, objetivo))
        except (FrozenRuntimeError, OSError):
            logger.info("No se pudo terminar la revisión del cofre", exc_info=True)
            return "No se pudo terminar la revisión. Cerrá Skyrim y MO2 y volvé a intentarlo."
        finally:
            self._revisando = False
        if self._revision.intacta:
            return "El cofre está intacto y la copia para jugar conserva su ejecutable y su SKSE."
        return "La revisión encontró archivos distintos de los guardados."

    async def solicitar(self, accion: str) -> str:
        estado = await self.estado()
        if accion not in estado.acciones:
            return "Esta acción no está disponible. Actualizá el estado del cofre."
        if accion == "abrir":
            return "La copia sigue guardada. Podés revisar su versión y la ruta de arranque en esta tarjeta."

        objetivo = self._objetivo()
        if accion == "verificar" and objetivo is not None:
            return await self._verificar(objetivo)
        coordinador = self._coordinador()
        if objetivo is None or coordinador is None or not coordinador.cofre_disponible:
            return _SIN_TELEGRAM

        try:
            if accion == "preparar":
                preparacion = self._preparacion()
                paso = await self._leer(preparacion.siguiente_paso) if preparacion else None
                if paso is None or preparacion is None:
                    return "La preparación cambió. Actualizá el estado del cofre."

                from sky_claw.app.comms.golden_master_hitl import PropuestaCofre

                propuesta = await self._comprobar(partial(preparacion.proponer, paso))
                if self._objetivo() != objetivo or self._coordinador() is not coordinador:
                    return "La configuración cambió. Actualizá el estado del cofre."
                return await coordinador.solicitar_desde_cofre(
                    "preparar",
                    propuesta=PropuestaCofre(_PASOS[paso], propuesta.resumen, partial(preparacion.ejecutar, propuesta)),
                )
            if accion == "sellar":
                lecturas = MemoriaDeLecturas()
                await self._comprobar(partial(_comprobar_sellado, objetivo, lecturas))
                if self._objetivo() != objetivo or self._coordinador() is not coordinador:
                    return "La configuración cambió. Actualizá el estado del cofre."
                return await coordinador.solicitar_desde_cofre(accion, lecturas=lecturas)
            return await coordinador.solicitar_desde_cofre(accion)
        except EntregaPresentacionError as exc:
            return str(exc)
        except (FrozenRuntimeError, OSError):
            logger.info("No se pudo iniciar la acción del cofre %r", accion, exc_info=True)
            return "No se pudo comprobar que el cofre esté listo. Revisá la copia y cerrá MO2 y Skyrim."
