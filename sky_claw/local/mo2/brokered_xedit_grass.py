"""Adaptador xEdit Fase A de Grass Cache bajo VFS Broker (PR-I).

Ejecuta los scripts Pascal solo lectura de Fase A (``list_grass_worldspaces.pas``
y ``list_zero_bound_grass.pas``) sobre el perfil CLONADO autorizado a través de
:class:`~sky_claw.local.mo2.vfs_broker.VfsExecutionBroker`, garantizando que xEdit
observe el overlay virtual real de MO2/USVFS y jamás el ``Data`` físico ni el
perfil original.

Propiedades del mecanismo:
- **Clon obligatorio**: ``profile`` debe ser distinto de ``source_profile``
  (fail-closed en construcción).
- **Atestación estricta**: re-verifica que la atestación devuelta por el worker
  coincida en ``profile``, ``profile_fingerprint``, ``relative_path``,
  ``visible_sha256`` y ``grandchild_sha256``.
- **Visibilidad del load order**: envía ``expected_plugins`` del clon (más los
  plugins solicitados) y falla cerrado si el worker reporta ``missing_plugins``.
- **Anti-fallo silencioso**: exige ``log_present is True``, ``exit_code == 0`` y
  cero errores reportados; nunca cae a standalone ni lee salidas stale.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import pathlib
from collections.abc import Awaitable, Mapping, Sequence
from typing import Literal, Protocol

from sky_claw.app.db.rollback_veto import exception_forbids_rollback, mark_unknown_terminality
from sky_claw.app.security.links import link_kind_or_raise_with_retry
from sky_claw.app.security.path_validator import PathValidator, assert_safe_component
from sky_claw.local.mo2.vfs_attestation import (
    VfsAttestationChallenge,
    VfsAttestationError,
    build_attestation_challenge,
    read_enabled_plugins,
)
from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsJobTimeoutError
from sky_claw.local.mo2.vfs_contracts import (
    XEDIT_GRASS_ALLOWED_SCRIPTS,
    XEDIT_GRASS_EXECUTABLE_NAMES,
    JsonValue,
    VfsJob,
    VfsJobResult,
)
from sky_claw.local.xedit.output_parser import XEditResult
from sky_claw.local.xedit.runner import DEFAULT_TIMEOUT, XEditTimeoutError, XEditValidationError
from sky_claw.local.xedit.script_staging import StagedScript, stage_scripts

logger = logging.getLogger(__name__)


class VfsBrokerGrassPhaseAProtocol(Protocol):
    """Subconjunto del broker requerido por el adaptador de Fase A."""

    async def wait_until_ready(self, *, timeout: float = ...) -> None: ...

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
        refresh_profile: bool = False,
    ) -> Awaitable[VfsJobResult]: ...


class BrokeredXEditGrassRunner:
    """Runner de Fase A que ejecuta xEdit sobre el clon dentro del worker USVFS."""

    data_visibility_domain: Literal["virtual_usvfs"] = "virtual_usvfs"

    def __init__(
        self,
        *,
        broker: VfsBrokerGrassPhaseAProtocol,
        instance_id: str,
        data_root: pathlib.Path,
        mods_dir: pathlib.Path,
        install_root: pathlib.Path,
        profile: str,
        source_profile: str,
        game_data_dir: pathlib.Path,
        xedit_exe: pathlib.Path,
        timeout: int = DEFAULT_TIMEOUT,
        refresh_profile: bool = True,
        path_validator: PathValidator | None = None,
    ) -> None:
        assert_safe_component(instance_id, field="instance_id")
        assert_safe_component(profile, field="profile")
        assert_safe_component(source_profile, field="source_profile")
        if profile.casefold() == source_profile.casefold():
            raise ValueError(
                f"Fase A brokered debe ejecutarse sobre el perfil clonado, nunca sobre el perfil original ({profile!r})."
            )
        if xedit_exe.name.casefold() not in XEDIT_GRASS_EXECUTABLE_NAMES:
            raise ValueError(
                f"Ejecutable xEdit no permitido para Fase A brokered: {xedit_exe.name!r} "
                f"(permitidos: {sorted(XEDIT_GRASS_EXECUTABLE_NAMES)})."
            )
        if timeout <= 0:
            raise ValueError(f"timeout debe ser positivo, recibido: {timeout}")

        self._broker = broker
        self._instance_id = instance_id
        self._data_root = data_root.resolve()
        self._mods_dir = mods_dir.resolve()
        self._install_root = install_root.resolve()
        self._profile = profile
        self._source_profile = source_profile
        self._game_data_dir = game_data_dir.resolve()
        self._xedit_exe = xedit_exe.resolve()
        self._timeout = timeout
        self._refresh_profile = refresh_profile
        self._validator = path_validator
        self._last_result: contextvars.ContextVar[VfsJobResult | None] = contextvars.ContextVar(
            f"vfs-xedit-grass-result-{id(self)}",
            default=None,
        )

    @property
    def xedit_path(self) -> pathlib.Path:
        """Ruta resuelta del ejecutable xEdit."""
        return self._xedit_exe

    @property
    def profile(self) -> str:
        """Perfil clonado sobre el que corre Fase A."""
        return self._profile

    @property
    def last_vfs_result(self) -> VfsJobResult | None:
        """Último ``VfsJobResult`` ligado a la invocación async actual."""
        return self._last_result.get()

    async def ensure_scripts_staged(self, script_names: Sequence[str]) -> list[StagedScript]:
        """Stagea únicamente scripts allowlisted de Fase A en ``Edit Scripts/``."""
        for name in script_names:
            if name not in XEDIT_GRASS_ALLOWED_SCRIPTS:
                raise XEditValidationError(
                    f"Script {name!r} no permitido en Fase A brokered "
                    f"(permitidos: {sorted(XEDIT_GRASS_ALLOWED_SCRIPTS)})."
                )
        if self._validator is not None:
            self._validator.validate(self._xedit_exe)
        edit_scripts_dir = self._xedit_exe.parent / "Edit Scripts"
        await asyncio.to_thread(self._verificar_destino_staging_sin_enlaces, edit_scripts_dir, script_names)
        return await asyncio.to_thread(
            stage_scripts,
            edit_scripts_dir,
            script_names,
        )

    def _verificar_destino_staging_sin_enlaces(
        self,
        edit_scripts_dir: pathlib.Path,
        script_names: Sequence[str],
    ) -> None:
        """Rechaza fail-closed symlinks/junctions en ``Edit Scripts`` o en los scripts destino."""
        objetivos: list[pathlib.Path] = [self._xedit_exe.parent, edit_scripts_dir]
        objetivos.extend(edit_scripts_dir / name for name in script_names)
        for ruta in objetivos:
            try:
                tipo = link_kind_or_raise_with_retry(ruta)
            except OSError as exc:
                raise XEditValidationError(
                    f"No se pudo inspeccionar el destino de staging '{ruta}' para enlaces: {exc}"
                ) from exc
            if tipo is not None:
                raise XEditValidationError(
                    f"El destino de staging '{ruta}' es un enlace ({tipo}): "
                    "se bloquea el staging de scripts para evitar escritura fuera de xEdit."
                )

    async def run_script(
        self,
        script_name: str,
        plugins: list[str],
        *,
        timeout: int | None = None,
    ) -> XEditResult:
        """Ejecuta un script solo lectura de Fase A dentro del worker USVFS."""
        if script_name not in XEDIT_GRASS_ALLOWED_SCRIPTS:
            raise XEditValidationError(
                f"Script {script_name!r} no permitido en Fase A brokered "
                f"(permitidos: {sorted(XEDIT_GRASS_ALLOWED_SCRIPTS)})."
            )
        if not plugins:
            raise XEditValidationError("plugins no puede estar vacío en Fase A brokered.")

        effective_timeout = timeout if timeout is not None else self._timeout
        if effective_timeout <= 0:
            raise XEditValidationError(f"timeout debe ser positivo, recibido: {effective_timeout}")

        try:
            await self._broker.wait_until_ready()
        except VfsBrokerError as exc:
            raise RuntimeError(f"VFS Broker no disponible para Fase A de Grass Cache: {exc}") from exc

        try:
            challenge = await asyncio.to_thread(
                build_attestation_challenge,
                data_root=self._data_root,
                mods_dir=self._mods_dir,
                profile=self._profile,
                physical_data_dir=self._game_data_dir,
            )
        except VfsAttestationError as exc:
            raise RuntimeError(
                f"No se pudo construir la atestación VFS del perfil clonado '{self._profile}': {exc}"
            ) from exc

        expected_plugins = await self._resolver_expected_plugins(plugins)
        job = VfsJob.create(
            instance_id=self._instance_id,
            profile=self._profile,
            tool_id="xedit_grass",
            payload={
                "xedit_exe": str(self._xedit_exe),
                "script_name": script_name,
                "plugins": list(plugins),
                "expected_plugins": list(expected_plugins),
            },
            timeout_seconds=float(effective_timeout),
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=(),
        )

        try:
            result = await self._broker.submit(
                job,
                challenge=challenge,
                install_root=self._install_root,
                data_root=self._data_root,
                mods_dir=self._mods_dir,
                virtual_data_dir=self._game_data_dir,
                refresh_profile=self._refresh_profile,
            )
        except VfsJobTimeoutError as exc:
            err = XEditTimeoutError(f"xEdit Fase A bajo VFS Broker excedió el timeout de {effective_timeout}s")
            if getattr(exc, "terminality_unknown", False) or exception_forbids_rollback(exc):
                mark_unknown_terminality(err, teardown_error=getattr(exc, "teardown_error", None))
            raise err from exc
        except VfsBrokerError as exc:
            raise RuntimeError(f"Ejecución brokered de xEdit Fase A falló: {exc}") from exc

        self._last_result.set(result)
        self._validar_resultado_worker(result, challenge=challenge)

        tool = result.tool_result
        processed_plugins = _string_list(tool.get("processed_plugins"))
        errors = _string_list(tool.get("errors"))
        if not result.success and result.message and result.message not in errors:
            errors.insert(0, result.message)

        return XEditResult(
            return_code=result.exit_code if result.exit_code is not None else -1,
            processed_plugins=processed_plugins,
            errors=errors,
            raw_stdout=result.stdout,
            raw_stderr=result.stderr,
        )

    async def _resolver_expected_plugins(self, plugins: Sequence[str]) -> tuple[str, ...]:
        """Lee los plugins habilitados del clon y asegura incluir los solicitados."""
        plugins_txt = self._data_root / "profiles" / self._profile / "plugins.txt"
        try:
            habilitados = await asyncio.to_thread(
                read_enabled_plugins,
                plugins_txt,
                game_data_dir=self._game_data_dir,
            )
        except VfsAttestationError as exc:
            raise RuntimeError(
                f"No se pudieron leer los plugins habilitados del perfil clonado '{self._profile}': {exc}"
            ) from exc

        combinados: list[str] = list(habilitados)
        vistos = {p.lower() for p in combinados}
        for plugin in plugins:
            if plugin.lower() not in vistos:
                vistos.add(plugin.lower())
                combinados.append(plugin)
        return tuple(combinados)

    def _validar_resultado_worker(
        self,
        result: VfsJobResult,
        *,
        challenge: VfsAttestationChallenge,
    ) -> None:
        """Verifica fail-closed atestación, visibilidad y evidencia de log del worker."""
        tool = result.tool_result
        missing = tool.get("missing_plugins")
        if isinstance(missing, list) and missing:
            faltantes = ", ".join(str(item) for item in missing)
            raise RuntimeError(
                f"Load order incompleto bajo USVFS en perfil clonado '{self._profile}': "
                f"faltan plugin(s) en el overlay virtual: {faltantes}"
            )

        failure_kind = tool.get("xedit_failure_kind")
        if failure_kind == "timeout":
            raise XEditTimeoutError(result.message or f"xEdit Fase A excedió el timeout de {self._timeout}s")

        if not result.success:
            detalle = result.message or result.stderr.strip() or f"exit code {result.exit_code}"
            raise RuntimeError(f"xEdit Fase A bajo VFS Broker falló: {detalle}")

        atestacion = result.attestation
        if not isinstance(atestacion, Mapping):
            raise RuntimeError("xEdit Fase A volvió sin atestación VFS estructurada (fail-closed).")
        if atestacion.get("profile") != self._profile:
            raise RuntimeError(
                f"Atestación VFS inválida: perfil observado {atestacion.get('profile')!r} "
                f"!= perfil clonado esperado {self._profile!r}."
            )
        if atestacion.get("profile_fingerprint") != challenge.profile_fingerprint:
            raise RuntimeError("Atestación VFS inválida: drift de profile_fingerprint durante la ejecución de Fase A.")
        if atestacion.get("relative_path") != challenge.relative_path.as_posix():
            raise RuntimeError(
                f"Atestación VFS inválida: canary observado {atestacion.get('relative_path')!r} "
                f"!= esperado {challenge.relative_path.as_posix()!r}."
            )
        if atestacion.get("visible_sha256") != challenge.sha256:
            raise RuntimeError("Atestación VFS inválida: visible_sha256 del canary no coincide.")
        if atestacion.get("grandchild_sha256") != challenge.sha256:
            raise RuntimeError("Atestación VFS inválida: grandchild_sha256 ausente o no coincide.")

        if tool.get("log_present") is not True:
            raise RuntimeError(
                "xEdit Fase A terminó sin acreditar el archivo de log -R: fresco de esta corrida (fail-closed)."
            )


def _string_list(value: JsonValue | None) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


__all__ = ["BrokeredXEditGrassRunner", "VfsBrokerGrassPhaseAProtocol"]
