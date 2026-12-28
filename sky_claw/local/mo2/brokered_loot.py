"""Proxy LOOT que conserva su contrato pero ejecuta dentro del worker USVFS."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import os
import pathlib
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, NoReturn, Protocol, cast

if TYPE_CHECKING:
    from sky_claw.local.mo2.vfs_broker import VfsExecutionBroker
    from sky_claw.local.mo2.wb315_orden import Entrega

from sky_claw.local.loot.cli import (
    DEFAULT_LOOT_INTERNAL_GAME_ID,
    LOOT_FAILURE_KIND_PRECONDITION,
    LOOT_FAILURE_KIND_TIMEOUT,
    LOOT_FAILURE_KINDS,
    LOOTNotFoundError,
    LOOTPreconditionError,
    LOOTTimeoutError,
    LOOTWorkerProtocolError,
)
from sky_claw.local.loot.data_root import (
    DEFAULT_LOOT_DATA_BASE,
    ensure_loot_data_path_exists,
    resolve_loot_data_path,
)
from sky_claw.local.loot.execution_witness import LootExecutionWitness, LootExecutionWitnessPayloadError
from sky_claw.local.loot.parser import LOOTResult
from sky_claw.local.mo2.load_order import LoadOrderFileResolver
from sky_claw.local.mo2.vfs_attestation import (
    VfsAttestationChallenge,
    VfsAttestationError,
    build_attestation_challenge,
    read_enabled_plugins,
)
from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsJobTimeoutError, job_no_remitido
from sky_claw.local.mo2.vfs_contracts import JsonValue, VfsJob, VfsJobResult
from sky_claw.local.mo2.vfs_quarantine import como_liberar

logger = logging.getLogger(__name__)

#: Nombres del CLI interno de MO2 (implementation detail privado, NO backend
#: productivo — decisión PR-0). El binario canónico del internal LOOT de MO2
#: es ``<instancia MO2>\loot\lootcli.exe``.
_MO2_INTERNAL_LOOT_NAMES: frozenset[str] = frozenset({"lootcli.exe", "loot-cli.exe"})


def _is_mo2_internal_loot(loot_exe: pathlib.Path, install_root: pathlib.Path) -> bool:
    """¿*loot_exe* es el LOOT interno de MO2 en vez del standalone oficial?

    Backend productivo (decisión de diseño, no debatible sin evidencia nueva):

    ``Sky-Claw → BrokeredLootRunner → MO2/USVFS → LOOT.exe standalone oficial``

    El internal LOOT de MO2 vive en el subárbol ``<instancia MO2>\\loot\\``
    (``lootcli.exe`` y compañía): su versión sigue al release de MO2 (no al
    binario standalone que opera el operador), MO2 lo reescribe en sus
    updates y su dialecto CLI puede divergir del standalone. Se rechaza
    fail-closed:

    * cualquier exe llamado ``lootcli.exe``/``loot-cli.exe`` (en cualquier
      lugar: es el nombre del wrapper CLI interno de MO2), y
    * cualquier exe dentro del subárbol ``<instancia MO2>\\loot\\`` (aunque
      se llame ``LOOT.exe``: es la copia que MO2 gestiona).

    El standalone del operador queda afuera tanto en ``C:\\Tools\\LOOT``
    como colocado junto a la instalación de MO2 (``<instancia MO2>\\loot.exe``
    — raíz de la instalación, no el subárbol ``loot\\``).

    **Case-insensitive por diseño (review FINDING A):** el target productivo
    es Windows, donde ``loot``, ``Loot`` y ``LOOT`` son el MISMO directorio.
    La comparación es del contrato lógico, no del filesystem host: se
    comparan ``Path.parts`` relativos a ``install_root`` con ``casefold``
    COMPONENTE POR COMPONENTE (tuplas puras). NO se hace ``lower()``/
    ``casefold()`` de la ruta completa para luego crear un ``Path``: eso
    mezclaría la comparación lógica con la resolución real del filesystem.
    La resolución real (``resolve()``) ya la hizo el constructor antes de
    llamar a esta función; aquí no se toca disco.
    """
    if loot_exe.name.casefold() in _MO2_INTERNAL_LOOT_NAMES:
        return True
    exe_parts = loot_exe.parts
    root_parts = install_root.parts
    if len(exe_parts) <= len(root_parts):
        return False
    # strict=False a propósito: se empareja solo el prefijo install_root.
    if any(a.casefold() != b.casefold() for a, b in zip(exe_parts, root_parts, strict=False)):
        return False
    return exe_parts[len(root_parts)].casefold() == "loot"


class VfsBrokerProtocol(Protocol):
    def submit(
        self,
        job: VfsJob,
        *,
        challenge: VfsAttestationChallenge,
        mo2_root: pathlib.Path | None = None,
        data_root: pathlib.Path | None = None,
        mods_dir: pathlib.Path | None = None,
        install_root: pathlib.Path | None = None,
        virtual_data_dir: pathlib.Path,
        overwrite_mod: str | None = None,
    ) -> Awaitable[VfsJobResult]: ...


class BrokeredLootRunner:
    """Implementa ``LOOTRunner.sort`` sin crear el subprocess en el daemon.

    PR-1: ``loot_data_path`` es el LOOT DATA ROOT propiedad de Sky-Claw
    (``--loot-data-path``). Ver ``sky_claw.local.loot.data_root`` para
    contrato upstream 0.29.1 y decisión de lifetime (persistente por
    instancia+perfil, no por operación). El daemon decide la ruta una sola
    vez y el worker no la reinventa.
    """

    def __init__(
        self,
        *,
        broker: VfsBrokerProtocol,
        instance_id: str,
        mo2_root: pathlib.Path | None = None,
        data_root: pathlib.Path | None = None,
        mods_dir: pathlib.Path | None = None,
        install_root: pathlib.Path | None = None,
        profile: str,
        game_data_dir: pathlib.Path,
        loot_exe: pathlib.Path,
        timeout: int,
        mutation_targets: Callable[[], tuple[pathlib.Path, ...]],
        overwrite_mod: str | None = None,
        loot_data_path: pathlib.Path | None = None,
        loot_data_base: pathlib.Path | None = None,
    ) -> None:
        self._broker = broker
        self._instance_id = instance_id
        resolved_data = data_root or mo2_root
        if resolved_data is None:
            raise ValueError("se requiere data_root o mo2_root")
        self._data_root = resolved_data.resolve()
        self._mods_dir = mods_dir.resolve() if mods_dir is not None else (self._data_root / "mods")
        self._install_root = (install_root or mo2_root or self._data_root).resolve()
        self._mo2_root = self._install_root
        self._profile = profile
        self._game_data_dir = game_data_dir.resolve()
        self._loot_exe = loot_exe.resolve()
        self._timeout = timeout
        self._mutation_targets = mutation_targets
        self._overwrite_mod = overwrite_mod
        # PR-1: data root de LOOT propiedad de Sky-Claw
        self._loot_data_base = (
            pathlib.Path(loot_data_base).resolve(strict=False)
            if loot_data_base is not None
            else DEFAULT_LOOT_DATA_BASE.resolve(strict=False)
        )
        self._loot_data_path: pathlib.Path | None
        if loot_data_path is not None:
            p = pathlib.Path(loot_data_path)
            if not p.is_absolute():
                raise ValueError(f"loot_data_path must be absolute, got {loot_data_path}")
            # No symlink escape si el repo tiene defensa (PathValidator)
            if p.is_symlink():
                raise ValueError("loot_data_path must not be a symlink")
            self._loot_data_path = p.resolve(strict=False)
        else:
            self._loot_data_path = None
        if _is_mo2_internal_loot(self._loot_exe, self._install_root):
            # Fail-closed: el backend productivo es el LOOT.exe standalone
            # oficial, nunca el loot\lootcli.exe interno de MO2 (ver
            # _is_mo2_internal_loot). Construir un runner sobre el internal
            # invalidaría la decisión de backend de forma silenciosa.
            raise ValueError(
                "F8 guard: el LOOT.exe resuelto es el LOOT interno de MO2 "
                f"({self._loot_exe}, en el subárbol {self._install_root / 'loot'} "
                "o llamado lootcli.exe), implementation detail privado. El backend "
                "productivo es el LOOT.exe standalone oficial del operador."
            )
        self._prepared: contextvars.ContextVar[VfsAttestationChallenge | None] = contextvars.ContextVar(
            f"vfs-attestation-{id(self)}",
            default=None,
        )
        self._last_result: contextvars.ContextVar[VfsJobResult | None] = contextvars.ContextVar(
            f"vfs-result-{id(self)}",
            default=None,
        )
        self._entrega: contextvars.ContextVar[tuple[Entrega, str] | None] = contextvars.ContextVar(
            f"vfs-orden-loot-{id(self)}", default=None
        )
        self._uso_mo2_gestionado: contextvars.ContextVar[bool] = contextvars.ContextVar(
            f"vfs-managed-mo2-{id(self)}",
            default=False,
        )

    @property
    def last_vfs_result(self) -> VfsJobResult | None:
        """Resultado ligado a la invocación async actual."""
        return self._last_result.get()

    @property
    def gestiono_mo2_stock(self) -> bool:
        """True si el último sort de esta task abrió y cerró MO2 original automáticamente."""
        return self._uso_mo2_gestionado.get()

    def _copia_stock(self) -> tuple[pathlib.Path, str] | None:
        from sky_claw.local.mo2 import wb315_stock

        return wb315_stock.es_copia_de_mo2(self._data_root)

    async def _broker_conectado(self) -> bool:
        esperar = getattr(self._broker, "wait_until_ready", None)
        if not callable(esperar):
            return True
        try:
            espera = esperar(timeout=0.05)
            if inspect.isawaitable(espera):
                await espera
            return True
        except VfsBrokerError:
            return False
        except TypeError:
            return True

    @property
    def install_root(self) -> pathlib.Path:
        return self._install_root

    @property
    def data_root(self) -> pathlib.Path:
        return self._data_root

    @property
    def mods_dir(self) -> pathlib.Path:
        return self._mods_dir

    @property
    def loot_data_path(self) -> pathlib.Path | None:
        return self._loot_data_path

    @property
    def loot_data_base(self) -> pathlib.Path:
        return self._loot_data_base

    @property
    def loot_exe(self) -> pathlib.Path:
        """``LOOT.exe`` que lanza el worker (su ``VERSIONINFO`` decide la rama del masterlist, PR-B)."""
        return self._loot_exe

    async def loot_exe_efectivo(self) -> pathlib.Path | None:
        """El ``LOOT.exe`` que va a lanzar ``sort``: el preflight mide la versión de ESTE binario.

        Fuente única con el lanzamiento (revisión adversarial PR #1192): el preflight del servicio no
        adivina el binario, se lo pregunta al runner. Ancla: tests/test_loot_preflight_exe_del_runner.py.
        """
        return self._loot_exe

    @property
    def game(self) -> str:
        """Id INTERNO del juego: el job siempre pide el default (``"game"`` del payload)."""
        return DEFAULT_LOOT_INTERNAL_GAME_ID

    @property
    def game_data_dir(self) -> pathlib.Path:
        """``Data`` físico del juego (su padre es el game root con ``Skyrim.ccc``)."""
        return self._game_data_dir

    def for_profile(self, profile: str) -> BrokeredLootRunner:
        """Crea un runner aislado que resuelve targets del perfil solicitado.

        PR-1: recalcula el LOOT data root para el nuevo perfil (aislamiento
        por perfil), usando la misma base e instance_id. Si el runner
        original no tenía loot_data_path (legacy/test), el nuevo tampoco
        (fail-closed en sort seguirá aplicando).
        """
        if profile == self._profile:
            return self
        resolver = LoadOrderFileResolver(mo2_root=self._data_root, profile=profile, solo_perfil=True)
        new_loot_data_path: pathlib.Path | None = None
        if self._loot_data_path is not None:
            try:
                new_loot_data_path = resolve_loot_data_path(
                    instance_id=self._instance_id,
                    profile=profile,
                    base_dir=self._loot_data_base,
                    game_path=self._game_data_dir.parent,
                    loot_exe=self._loot_exe,
                    mods_dir=self._mods_dir,
                    data_root=self._data_root,
                )
            except Exception:
                # Si la resolución falla (perfil hostil), fail-closed en sort
                # igualmente — no crear un path inventado
                new_loot_data_path = None
        return BrokeredLootRunner(
            broker=self._broker,
            instance_id=self._instance_id,
            data_root=self._data_root,
            mods_dir=self._mods_dir,
            install_root=self._install_root,
            profile=profile,
            game_data_dir=self._game_data_dir,
            loot_exe=self._loot_exe,
            timeout=self._timeout,
            mutation_targets=lambda: tuple(resolver.resolve().files),
            overwrite_mod=self._overwrite_mod,
            loot_data_path=new_loot_data_path,
            loot_data_base=self._loot_data_base,
        )

    def mutation_targets(self) -> tuple[pathlib.Path, ...]:
        """Devuelve los targets fisicos que el daemon debe snapshotear."""
        return tuple(path.resolve() for path in self._mutation_targets())

    async def _motivo_ini_de_lectura(self) -> str | None:
        if getattr(self._broker, "perfil_lectura_wb315", None) != self._profile:
            return None
        from sky_claw.local.mo2.wb315_externo import ini_para_ordenar

        if await asyncio.to_thread(ini_para_ordenar, self._data_root, self._profile):
            return None
        return (
            "Antes de ordenar, revisá que Skyrim.ini del perfil de la copia tenga "
            "bEnableFileSelection=1 en [Launcher]. Usá sólo la copia de laboratorio."
        )

    async def motivo_si_el_backend_no_puede_servir(self) -> str | None:
        """¿Por qué el broker rechazaría esta corrida AHORA? ``None`` si puede servirla (H-6).

        Las dos condiciones que hacen que ``submit`` rechace el job y que se conocen antes de preguntarle
        al operador, en el mismo orden que ``BrokeredDynDOLODSpawn.preflight_backend``: la instancia en
        cuarentena (estado local, se mira primero y trae el procedimiento para liberarla) y el bridge de
        MO2 sin conectar (espera el plazo corto del broker y reutiliza SU motivo). Sólo lee y espera: no
        abre sesiones ni remite jobs. Un broker que no expone esos atributos con su forma real (motivo
        ``str``, espera awaitable) —dobles de test que sólo implementan ``submit``— se trata como «puede
        servir»: decide ``submit``, que sigue rechazando con el mismo motivo.
        """
        cuarentena = self._motivo_de_cuarentena()
        if cuarentena is not None:
            return cuarentena
        copia = self._copia_stock()
        if copia is not None and not await self._broker_conectado():
            from sky_claw.local.mo2 import wb315_stock

            raiz, ident = copia
            try:
                await asyncio.to_thread(wb315_stock.validar_copia_para_loot, raiz, ident, self._profile)
            except (OSError, ValueError) as exc:
                return f"copia stock no válida para abrir MO2 automáticamente: {exc}"
            return self._motivo_de_cuarentena()
        esperar = getattr(self._broker, "wait_until_ready", None)
        if callable(esperar):
            try:
                espera = esperar()
                if inspect.isawaitable(espera):
                    await espera
            except VfsBrokerError as exc:
                # La cuarentena puede haber entrado MIENTRAS se esperaba: manda sobre el motivo del bridge.
                return (
                    self._motivo_de_cuarentena() or str(exc).strip() or "el broker no tiene el bridge de MO2 conectado"
                )
        motivo_ini = await self._motivo_ini_de_lectura()
        # Se relee al terminar la espera: el productor de cuarentena corre en el mismo loop durante el ``await``.
        return self._motivo_de_cuarentena() or motivo_ini

    def _motivo_de_cuarentena(self) -> str | None:
        cuarentena = getattr(self._broker, "quarantine_reason", None)
        if not isinstance(cuarentena, str):
            return None
        return (
            f"la instancia MO2 está en cuarentena por terminalidad indeterminada: {cuarentena}. "
            f"{como_liberar(self._install_root)}"
        )

    async def prepare_attestation(self) -> VfsAttestationChallenge:
        """Captura el fingerprint pre-HITL sin arrancar ningún worker."""
        challenge = await asyncio.to_thread(
            build_attestation_challenge,
            data_root=self._data_root,
            mods_dir=self._mods_dir,
            profile=self._profile,
            physical_data_dir=self._game_data_dir,
        )
        self._prepared.set(challenge)
        return challenge

    async def _take_or_build_challenge(self) -> VfsAttestationChallenge:
        challenge = self._prepared.get()
        self._prepared.set(None)
        if challenge is not None:
            return challenge
        return await asyncio.to_thread(
            build_attestation_challenge,
            data_root=self._data_root,
            mods_dir=self._mods_dir,
            profile=self._profile,
            physical_data_dir=self._game_data_dir,
        )

    async def _expected_plugins(self) -> tuple[str, ...]:
        """Plugins habilitados del perfil que el worker exige visibles (C2).

        Misma lectura canónica que DynDOLOD (``brokered_dyndolod.spawn``) y que el
        fingerprint del perfil: primary plugins + habilitados de ``plugins.txt``.
        Un ``plugins.txt`` ilegible o ambiguo no arma el job: sin la lista
        completa no hay prueba de visibilidad.
        """
        plugins_path = self._data_root / "profiles" / self._profile / "plugins.txt"
        try:
            return await asyncio.to_thread(read_enabled_plugins, plugins_path, game_data_dir=self._game_data_dir)
        except VfsAttestationError as exc:
            raise LOOTPreconditionError(
                f"No se pudieron leer los plugins habilitados del perfil ({exc}): sin la lista "
                "completa no se puede probar su visibilidad bajo USVFS y LOOT no se lanza."
            ) from exc

    def clear_prepared_attestation(self) -> None:
        """Descarta el preview ligado a la invocación async actual."""
        self._prepared.set(None)

    async def asentar_tras_sort(self) -> bool:
        return await self.asentar_tras_sort_con_transaccion(None)

    async def asentar_tras_sort_con_transaccion(self, tx_loot: int | None) -> bool:
        """Ejecuta el asentamiento post-LOOT de MO2 original si esta corrida lo gestionó."""
        entrega = self._entrega.get()
        self._entrega.set(None)
        if entrega is not None:
            anterior, job_id = entrega
            broker = cast("VfsExecutionBroker", self._broker)
            if tx_loot is None:
                return await anterior.asentar(broker, job_id)
            return await anterior.asentar(broker, job_id, tx_loot=tx_loot)
        gestionado = self._uso_mo2_gestionado.get()
        self._uso_mo2_gestionado.set(False)
        if not gestionado:
            return False
        copia = self._copia_stock()
        if copia is None:
            raise ValueError("Ya no se puede acreditar la copia de MO2 que ejecutó LOOT.")
        from sky_claw.local.mo2 import wb315_stock

        raiz, ident = copia
        await wb315_stock.asentar_mo2_post_loot(raiz, ident, self._profile, cast("VfsExecutionBroker", self._broker))
        return True

    async def sort(self, *, update_masterlist: bool = False) -> LOOTResult:
        self._entrega.set(None)
        # PR-1: fail-closed si falta loot_data_path en productivo
        if self._loot_data_path is None:
            raise ValueError(
                "F8 guard / PR-1: loot_data_path ausente — el backend productivo "
                "de Sky-Claw NUNCA ejecuta LOOT.exe sin --loot-data-path explícito."
            )
        # Asegurar que el root exista (padres). LOOT crea el root con
        # create_directory, pero requiere padre existente.
        try:
            ensure_loot_data_path_exists(self._loot_data_path)
        except Exception as exc:
            raise ValueError(f"loot_data_path no se pudo asegurar en disco: {exc}") from exc
        challenge = await self._take_or_build_challenge()
        targets = await asyncio.to_thread(self.mutation_targets)
        expected_plugins = await self._expected_plugins()
        job = VfsJob.create(
            instance_id=self._instance_id,
            profile=self._profile,
            tool_id="loot_sort",
            payload={
                "loot_exe": str(self._loot_exe),
                # Id INTERNO de Sky-Claw, no el string de CLI: el worker valida
                # contra la MISMA frontera (LOOT_CLI_GAME_IDENTIFIERS de
                # sky_claw.local.loot.cli) y la traducción al dialecto de
                # `--game` ocurre una sola vez, en el runner (PR-0).
                "game": self.game,
                "update_masterlist": update_masterlist,
                # PR-1: data root propiedad de Sky-Claw, explícito, estable
                "loot_data_path": str(self._loot_data_path),
                # C2: el worker verifica CADA plugin habilitado en el Data virtual
                # antes de lanzar LOOT (mismo gate que DynDOLOD y Synthesis).
                "expected_plugins": list(expected_plugins),
            },
            timeout_seconds=float(self._timeout),
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=targets,
        )
        self._uso_mo2_gestionado.set(False)
        copia = self._copia_stock()
        gestionar_mo2 = copia is not None and not await self._broker_conectado()
        if gestionar_mo2 and (cuarentena := self._motivo_de_cuarentena()) is not None:
            raise LOOTPreconditionError(cuarentena)
        anterior = None
        if not gestionar_mo2 and getattr(self._broker, "perfil_lectura_wb315", None) == self._profile:
            from sky_claw.local.mo2 import wb315_orden

            if motivo_ini := await self._motivo_ini_de_lectura():
                raise LOOTPreconditionError(motivo_ini)
            try:
                anterior = await wb315_orden.antes(
                    cast("VfsExecutionBroker", self._broker), self._data_root, self._game_data_dir.parent, self._profile
                )
            except (OSError, ValueError, RuntimeError) as exc:
                raise LOOTPreconditionError(
                    "Antes de ordenar, comprobá que MO2 muestre el perfil de lectura y el mismo orden que en disco."
                ) from exc
        try:
            if gestionar_mo2:
                from sky_claw.local.mo2 import wb315_stock

                assert copia is not None
                raiz, ident = copia
                self._uso_mo2_gestionado.set(True)
                async with wb315_stock.sesion_mo2_para_loot(
                    raiz, ident, self._profile, cast("VfsExecutionBroker", self._broker)
                ):
                    result = await self._broker.submit(
                        job,
                        challenge=challenge,
                        data_root=self._data_root,
                        mods_dir=self._mods_dir,
                        install_root=self._install_root,
                        virtual_data_dir=self._game_data_dir,
                        overwrite_mod=self._overwrite_mod,
                    )
            else:
                result = await self._broker.submit(
                    job,
                    challenge=challenge,
                    data_root=self._data_root,
                    mods_dir=self._mods_dir,
                    install_root=self._install_root,
                    virtual_data_dir=self._game_data_dir,
                    overwrite_mod=self._overwrite_mod,
                )
        except VfsJobTimeoutError as exc:
            # PR-2: este proxy conserva el contrato de LOOTRunner.sort ("Raises
            # LOOTTimeoutError"). El timeout del broker usa el MISMO valor que el
            # del runner del worker pero arranca antes (incluye lanzamiento y
            # attestation), así que en un cuelgue real es el que dispara primero;
            # sin esta traducción el camino productivo reportaría un error
            # genérico donde el directo reporta TIMEOUT.
            err = LOOTTimeoutError(self._timeout)
            if getattr(exc, "terminality_unknown", False):
                from sky_claw.app.db.rollback_veto import mark_unknown_terminality

                mark_unknown_terminality(err, teardown_error=getattr(exc, "teardown_error", None))
            raise err from exc
        except VfsBrokerError as exc:
            # P23 (rig MVP 10/12): un job que el broker nunca remitió no tiene worker ni LOOT vivo. Es una
            # precondición, terminal para LOOTService (restaura y libera la reserva), no un error inesperado.
            if not job_no_remitido(exc):
                raise
            raise LOOTPreconditionError(str(exc)) from exc
        self._last_result.set(result)
        tool = result.tool_result
        # El worker mezcla la evidencia de visibilidad en TODO resultado que pasó
        # el gate: ``missing_plugins == []`` es la forma normal de éxito y de
        # fallo posterior al gate. Sólo una lista no vacía (o malformada) es rechazo.
        if "missing_plugins" in tool and tool.get("missing_plugins") != []:
            _visibility_failure(result, tool.get("missing_plugins"))
        failure_kind = tool.get("loot_failure_kind")
        if failure_kind is not None:
            _typed_worker_failure(result, failure_kind, timeout=self._timeout)
        if anterior is not None and result.success and result.job_id == job.job_id and result.exit_code == 0:
            self._entrega.set((anterior, job.job_id))
        sorted_plugins = _string_list(tool.get("sorted_plugins"))
        warnings = _string_list(tool.get("warnings"))
        errors = _string_list(tool.get("errors"))
        if not result.success and result.message and result.message not in errors:
            errors.insert(0, result.message)
        return LOOTResult(
            return_code=result.exit_code if result.exit_code is not None else -1,
            sorted_plugins=sorted_plugins,
            warnings=warnings,
            errors=errors,
            missing_patches=_missing_patches(tool.get("missing_patches")),
            raw_stdout=result.stdout,
            raw_stderr=result.stderr,
            execution_witness=_execution_witness(tool.get("execution_witness")),
        )


#: Lo que devuelve el reconstructor de la guardia: el runner productivo u otra guardia F8.
ReconstructorDeLoot = Callable[[str], "BrokeredLootRunner | VfsRequiredLootRunner"]


class VfsRequiredLootRunner:
    """Guardia F8: impide reconstruir un subprocess standalone de LOOT.

    Sin ``reconstruir`` es la guardia de siempre y ``sort`` falla con su motivo.

    Con ``reconstruir``, cada ``sort`` intenta armar de nuevo el runner productivo con las rutas vigentes. El arranque
    lo pasa cuando el broker existe pero faltaban rutas. Así, el LOOT que el operador instala o registra después del
    arranque se usa sin reiniciar (rig MVP del 2026-12-07, P10d). La guardia no abre un camino standalone: el
    reconstructor pasa por :func:`build_vfs_loot_runner`. Si sigue faltando algo, devuelve otra guardia y ``sort``
    falla con el motivo NUEVO. El runner productivo se arma una sola vez y se reusa.
    """

    def __init__(
        self,
        message: str,
        *,
        reconstruir: ReconstructorDeLoot | None = None,
        perfil: str | None = None,
    ) -> None:
        self._message = message
        self._reconstruir = reconstruir
        self._perfil = perfil
        self._runner: BrokeredLootRunner | None = None
        # Preflights superpuestos (GUI y agente) comparten UN rearmado: el runner atestado es el que ejecuta.
        self._rearmando = asyncio.Lock()

    def rearmable(self, reconstruir: ReconstructorDeLoot, *, perfil: str) -> VfsRequiredLootRunner:
        """Esta misma guardia, pero que intenta rearmarse en cada ``sort`` (ver la clase)."""
        return VfsRequiredLootRunner(self._message, reconstruir=reconstruir, perfil=perfil)

    def for_profile(self, profile: str) -> VfsRequiredLootRunner:
        if self._reconstruir is None or profile == self._perfil:
            return self
        return VfsRequiredLootRunner(self._message, reconstruir=self._reconstruir, perfil=profile)

    async def motivo_si_el_backend_no_puede_servir(self) -> str | None:
        """H-6: por qué ``sort`` fallaría AHORA, antes de preguntarle al operador; ``None`` si puede correr.

        La guardia permanente (sin ``reconstruir``) es lo que ``AppContext`` inyecta cuando no hay broker
        (falta ``ModOrganizer.exe``): ya sabe que ``sort`` va a fallar y con qué motivo. La rearmable (broker
        vivo, LOOT sin rutas al arrancar) se rearma ACÁ, con las rutas vigentes: si sigue faltando algo
        devuelve el motivo nuevo, y si se rearma, el runner queda guardado (``sort`` reusa ese mismo) y la
        pregunta pasa al broker (cuarentena, bridge).
        """
        if self._reconstruir is None:
            return self._message
        try:
            runner = await self.runner_efectivo()
        except LOOTNotFoundError as exc:
            return str(exc)
        return await runner.motivo_si_el_backend_no_puede_servir()

    async def prepare_attestation(self) -> VfsAttestationChallenge:
        """La atestación pre-HITL del runner rearmado: lo aprobado es lo que ejecuta ese mismo runner."""
        runner = await self.runner_efectivo()
        return await runner.prepare_attestation()

    def clear_prepared_attestation(self) -> None:
        if self._runner is not None:
            self._runner.clear_prepared_attestation()

    async def runner_efectivo(self) -> BrokeredLootRunner:
        """Comparte el runner del perfil entre el preview, el snapshot y la ejecución."""
        return self._runner if self._runner is not None else await self._rearmar()

    async def _rearmar(self) -> BrokeredLootRunner:
        async with self._rearmando:
            # Re-chequeo bajo el lock: otro preflight pudo terminar de rearmar mientras se esperaba.
            if self._runner is not None:
                return self._runner
            if self._reconstruir is None or self._perfil is None:
                raise LOOTNotFoundError(self._message)
            # Lee disco (INI de MO2, rutas). Hilo *daemon* con el techo de los detectores, como las lecturas de la instancia
            # en el arranque: un volumen lento o desconectado no puede colgar el sort ni el cierre (los hilos de
            # ``asyncio.to_thread`` los joinea ``asyncio.run`` sin timeout). Review Codex #1132.
            from sky_claw import config
            from sky_claw.local.auto_detect import run_off_loop

            reconstruir, perfil, techo = self._reconstruir, self._perfil, config.SEARCH_TIMEOUT_SECONDS
            try:
                runner = await asyncio.wait_for(run_off_loop(lambda: reconstruir(perfil)), timeout=techo)
            except TimeoutError as exc:
                raise LOOTNotFoundError(
                    f"{self._message} Rearmar el runner de LOOT superó {techo}s (¿disco lento o desconectado?)."
                ) from exc
            except Exception as exc:
                raise LOOTNotFoundError(f"{self._message} No se pudo rearmar el runner de LOOT: {exc}") from exc
            if isinstance(runner, VfsRequiredLootRunner):
                raise LOOTNotFoundError(runner._message)
            self._runner = runner
            logger.info("LOOT: runner productivo rearmado para el perfil %s tras el arranque.", self._perfil)
            return runner

    async def loot_exe_efectivo(self) -> pathlib.Path | None:
        """El ``LOOT.exe`` que va a lanzar ``sort``, o ``None`` si todavía no hay LOOT que lanzar.

        Rearma igual que ``sort`` (mismas rutas vigentes, mismo techo de tiempo) y deja armado el runner
        que ``sort`` reusa: el preflight mide el binario que efectivamente corre, también el que el operador
        instaló después del arranque. Sin LOOT contesta ``None`` (versión desconocida) y no lanza: el motivo
        lo da ``sort``, que sigue fallando cerrado con :class:`LOOTNotFoundError`.
        """
        try:
            return (await self.runner_efectivo()).loot_exe
        except LOOTNotFoundError:
            return None

    async def asentar_tras_sort(self) -> bool:
        if self._runner is None:
            return False
        return await self._runner.asentar_tras_sort()

    async def asentar_tras_sort_con_transaccion(self, tx_loot: int | None) -> bool:
        if self._runner is None:
            return False
        return await self._runner.asentar_tras_sort_con_transaccion(tx_loot)

    async def sort(self, *, update_masterlist: bool = False) -> LOOTResult:
        runner = await self.runner_efectivo()
        return await runner.sort(update_masterlist=update_masterlist)


#: Único nombre del LOOT standalone que se adopta de ``[customExecutables]``.
_NOMBRE_DEL_LOOT_STANDALONE = "loot.exe"


def loot_registrado_en_la_instancia_mo2(mo2_root: pathlib.Path) -> pathlib.Path | None:
    """El ``LOOT.exe`` standalone que la instancia MO2 declara en ``[customExecutables]``, o ``None``.

    Es la fuente más fiel del LOOT del operador: MO2 lo lanza desde ahí. Nunca lanza, y falla cerrado (``None``)
    en estos casos:

    - no hay INI de instancia, o ``[customExecutables]`` tiene anomalías (``leer_ejecutables_de_mo2``);
    - el binario es relativo o no existe;
    - es el LOOT interno de MO2 (``_is_mo2_internal_loot``), que el runner rechazaría igual;
    - hay dos LOOT distintos y ningún criterio para elegir.
    """
    from sky_claw.app.core.path_resolver import ini_de_la_instancia_mo2
    from sky_claw.local.frozen_runtime.effective_runtime.mo2_ini import leer_ejecutables_de_mo2

    ini = ini_de_la_instancia_mo2(mo2_root)
    if ini is None:
        return None
    ejecutables = leer_ejecutables_de_mo2(ini)
    anomalias = [e.anomalia for e in ejecutables if e.anomalia]
    if anomalias:
        logger.warning("LOOT: [customExecutables] de %s tiene anomalías; no se adopta su LOOT: %s", ini, anomalias)
        return None
    try:
        raiz = mo2_root.resolve()
    except OSError:
        return None
    candidatos: dict[str, pathlib.Path] = {}
    for ejecutable in ejecutables:
        binario = pathlib.Path(ejecutable.binary)
        if binario.name.casefold() != _NOMBRE_DEL_LOOT_STANDALONE or not binario.is_absolute():
            continue
        try:
            if not binario.is_file():
                continue
            resuelto = binario.resolve()
        except OSError:
            continue
        if _is_mo2_internal_loot(resuelto, raiz):
            continue
        candidatos.setdefault(os.path.normcase(str(resuelto)), resuelto)
    if len(candidatos) > 1:
        logger.warning(
            "LOOT: la instancia %s declara %d LOOT distintos; no se elige ninguno: %s",
            mo2_root,
            len(candidatos),
            sorted(candidatos),
        )
        return None
    return next(iter(candidatos.values()), None)


def build_vfs_loot_runner(
    *,
    broker: VfsBrokerProtocol | None,
    instance_id: str | None,
    mo2_root: pathlib.Path | None = None,
    data_root: pathlib.Path | None = None,
    mods_dir: pathlib.Path | None = None,
    install_root: pathlib.Path | None = None,
    game_path: pathlib.Path | None,
    loot_exe: pathlib.Path | None,
    profile: str,
    timeout: int = 120,
    loot_data_path: pathlib.Path | None = None,
    loot_data_base: pathlib.Path | None = None,
) -> BrokeredLootRunner | VfsRequiredLootRunner:
    """Construye el runner productivo o un guard F8 sin fallback directo.

    PR-1: resuelve el LOOT data root propiedad de Sky-Claw si no se pasa
    explícito. El root es persistente por instancia+perfil (no por operación)
    para no romper bootstrap de masterlist/settings.
    """
    if broker is None or instance_id is None:
        return VfsRequiredLootRunner(
            "F8 guard: LOOT requiere el VfsExecutionBroker de MO2/USVFS; no se creara un subprocess standalone."
        )
    if game_path is None or loot_exe is None or not loot_exe.is_file():
        return VfsRequiredLootRunner("F8 guard: faltan rutas verificadas de Skyrim o LOOT para ejecutar bajo USVFS.")
    effective_data = data_root or mo2_root
    if effective_data is None:
        return VfsRequiredLootRunner("F8 guard: falta la ruta de datos de MO2 para ejecutar bajo USVFS.")
    resolver = LoadOrderFileResolver(mo2_root=effective_data, profile=profile, solo_perfil=True)
    try:
        # PR-1: resolver loot_data_path si no viene explícito
        resolved_loot_data_path = loot_data_path
        if resolved_loot_data_path is None:
            try:
                resolved_loot_data_path = resolve_loot_data_path(
                    instance_id=instance_id,
                    profile=profile,
                    base_dir=loot_data_base,
                    game_path=game_path,
                    loot_exe=loot_exe,
                    mods_dir=mods_dir or (effective_data / "mods"),
                    data_root=effective_data,
                )
            except Exception as exc:
                return VfsRequiredLootRunner(f"F8 guard / PR-1: no se pudo resolver loot_data_path: {exc}")
        return BrokeredLootRunner(
            broker=broker,
            instance_id=instance_id,
            data_root=effective_data,
            mods_dir=mods_dir or (effective_data / "mods"),
            install_root=install_root or mo2_root or effective_data,
            profile=profile,
            game_data_dir=game_path / "Data",
            loot_exe=loot_exe,
            timeout=timeout,
            mutation_targets=lambda: tuple(resolver.resolve().files),
            loot_data_path=resolved_loot_data_path,
            loot_data_base=loot_data_base,
        )
    except ValueError as exc:
        # F8: mismo patrón fail-closed que los otros guards del factory —
        # un backend inválido (p. ej. el loot\lootcli.exe interno de MO2,
        # anclado por _is_mo2_internal_loot) no se convierte en subprocess.
        # El mensaje del constructor ya lleva el prefijo "F8 guard:".
        return VfsRequiredLootRunner(str(exc))


def _visibility_failure(result: VfsJobResult, missing: JsonValue | None) -> NoReturn:
    """El worker rechazó el dispatch: plugins habilitados invisibles en el Data virtual (C2).

    Es una precondición (LOOT no se lanzó), no un fallo de proceso. La clave sólo
    la produce el gate de visibilidad del worker (``_expected_plugins_visibility``)
    con ``success=False`` y una lista no vacía (la vacía es evidencia de éxito del
    gate y el caller no llega acá): cualquier otra forma es
    un mensaje fuera de contrato y no se usa como evidencia.

    Raises:
        LOOTPreconditionError: la lista de invisibles es válida.
        LOOTWorkerProtocolError: la clave está presente con otra forma o con ``success=True``.
    """
    if (
        result.success
        or not isinstance(missing, list)
        or not missing
        or any(not isinstance(nombre, str) or not nombre for nombre in missing)
    ):
        raise LOOTWorkerProtocolError(
            "resultado del worker contradictorio: missing_plugins fuera de contrato "
            f"(success={result.success!r}, missing_plugins={missing!r})"
        )
    nombres = ", ".join(str(nombre) for nombre in missing)
    raise LOOTPreconditionError(
        "Load order incompleto bajo USVFS: estos plugins habilitados no son visibles en el Data "
        f"virtual y LOOT no se lanzó (los descartaría de plugins.txt): {nombres}. Verificá en MO2 "
        "que sus mods estén habilitados e instalados."
    )


def _typed_worker_failure(result: VfsJobResult, failure_kind: JsonValue, *, timeout: int) -> NoReturn:
    """PR-2: re-lanza la excepción de ``LOOTRunner`` que el worker tipó.

    El worker emite ``loot_failure_kind`` SÓLO con ``success=False`` y un valor
    de ``LOOT_FAILURE_KINDS`` (``vfs_worker._loot_failure_execution``, que
    valida ambos). Cualquier otra combinación — ``success=True`` con kind, o un
    kind desconocido — es un resultado contradictorio: ni el kind ni el
    ``success`` son confiables, así que no se re-tipa a timeout/precondición ni
    se degrada a un fallo de proceso genérico: :class:`LOOTWorkerProtocolError`.

    Raises:
        LOOTTimeoutError / LOOTPreconditionError: el fallo tipado del worker.
        LOOTWorkerProtocolError: el resultado viola el contrato de transporte.
    """
    if not result.success:
        if failure_kind == LOOT_FAILURE_KIND_TIMEOUT:
            fallo = LOOTTimeoutError(timeout)
            # Sólo el worker atestigua el reap de LOOT. Un campo presente
            # ilegible se considera indeterminado.
            fallo.terminality_unknown = result.tool_result.get("terminality_unknown", False) is not False
            raise fallo
        if failure_kind == LOOT_FAILURE_KIND_PRECONDITION:
            raise LOOTPreconditionError(result.message or "Precondición headless de LOOT fallida en el worker.")
    raise LOOTWorkerProtocolError(
        f"Resultado del worker LOOT contradictorio: loot_failure_kind={failure_kind!r} con "
        f"success={result.success!r}. El contrato sólo admite un kind de {sorted(LOOT_FAILURE_KINDS)} "
        "con success=False; ningún campo de este resultado es confiable."
    )


def _execution_witness(value: JsonValue | None) -> LootExecutionWitness | None:
    """PR-2: valida el testigo con schema CERRADO; ausente → ``None``.

    ``None`` (ausente) nunca es atribuible: el servicio falla con
    EXECUTION_NOT_ATTRIBUTABLE. Un testigo PRESENTE que no cumple el schema v1
    no es "falta de evidencia" sino un mensaje fuera de contrato: no se
    convierte en evidencia ni se degrada a "sin testigo" (el diagnóstico de
    no-atribuible apuntaría al mutex) — :class:`LOOTWorkerProtocolError`.

    Raises:
        LOOTWorkerProtocolError: ``execution_witness`` presente e inválido.
    """
    if value is None:
        return None
    try:
        return LootExecutionWitness.from_payload(value)
    except LootExecutionWitnessPayloadError as exc:
        raise LOOTWorkerProtocolError(
            f"execution_witness fuera del schema cerrado v1 en el resultado del worker LOOT: {exc}"
        ) from exc


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _missing_patches(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    parsed: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        if all(isinstance(key, str) and isinstance(field, str) for key, field in item.items()):
            parsed.append(dict(item))
    return parsed
