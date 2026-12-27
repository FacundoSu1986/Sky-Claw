"""Pandora bajo MO2/USVFS (T-27): el lanzador brokered y su resolvedor.

Suelta, Pandora lee el ``Data`` físico y no ve los mods de MO2. Con ``pandora_backend = "brokered"`` corre
dentro de MO2 y los ve. Lo que cambia es solo el spawn (``pandora_lanzador``): ``Settings.json``, la salida
``<juego>/Pandora_Output``, el lock, el journal y el rollback son los de siempre. La salida está fuera de
``Data``, así que MO2 no la redirige y el usuario no tiene que crear ni habilitar ningún mod.

El selector es explícito y no hay fallback: pedir ``brokered`` sin poder cumplirlo devuelve una guardia que
no lanza nada. La terminalidad la decide el broker, que marca con el veto de rollback toda excepción sin final
probado; acá se propaga tal cual (o encadenada) y el runner la consulta.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import pathlib

from sky_claw.local.mo2.brokered_bodyslide import VfsBrokerProtocol
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, build_attestation_challenge, read_enabled_plugins
from sky_claw.local.mo2.vfs_broker import VfsJobTimeoutError
from sky_claw.local.mo2.vfs_contracts import PANDORA_EXECUTABLE_NAMES, JsonValue, VfsJob
from sky_claw.local.tools.pandora_lanzador import PedidoDePandora
from sky_claw.local.tools.pandora_settings import misma_ruta, ruta_de_settings

logger = logging.getLogger(__name__)

PANDORA_BACKEND_STANDALONE = "standalone"
PANDORA_BACKEND_BROKERED = "brokered"

#: Barrera de contención, hermana de las de DynDOLOD, Synthesis y BodySlide. Con ``False``, pedir ``brokered``
#: devuelve la guardia. Se levanta en un PR propio, con la corrida real en Windows + MO2 y el visto bueno del
#: propietario; es un literal a propósito: ni la config ni el entorno la cambian. Ancla:
#: ``tests/test_brokered_pandora.py``.
_CONTENCION_PANDORA_VERIFICADA = False

_MOTIVO_DE_LA_BARRERA = (
    "correr Pandora dentro de MO2 todavía no está habilitado en esta versión (_CONTENCION_PANDORA_VERIFICADA). "
    'No se lanzó nada. Para correrla como siempre, poné pandora_backend = "standalone" en config.toml y reiniciá '
    "Sky-Claw."
)


def _sha256_de(ruta: pathlib.Path) -> str:
    with ruta.open("rb") as archivo:
        return hashlib.file_digest(archivo, "sha256").hexdigest()


class BrokeredPandoraLanzador:
    """Pide el spawn al broker de la instancia con ``tool_id="pandora"``."""

    def __init__(
        self,
        *,
        broker: VfsBrokerProtocol,
        instance_id: str,
        profile: str,
        data_root: pathlib.Path,
        mods_dir: pathlib.Path,
        install_root: pathlib.Path,
        virtual_data_dir: pathlib.Path,
    ) -> None:
        self._broker = broker
        self._instance_id = instance_id
        self._profile = profile
        self._data_root = data_root
        self._mods_dir = mods_dir
        self._install_root = install_root
        self._virtual_data_dir = virtual_data_dir

    def motivo_para_no_lanzar(self, exe: pathlib.Path, game_path: pathlib.Path) -> str | None:
        """El exe y el juego del pedido tienen que ser los de esta instancia. Bloqueante."""
        if exe.name.casefold() not in PANDORA_EXECUTABLE_NAMES:
            return f"'{exe.name}' no es un ejecutable de Pandora conocido"
        if not exe.is_file():
            return f"no existe el ejecutable de Pandora '{exe}'"
        data = self._virtual_data_dir
        if not data.is_dir():
            return f"no existe la carpeta Data del juego ({data}): revisá la ruta de Skyrim en la configuración"
        if not misma_ruta((game_path / "Data").resolve(), data.resolve()):
            return f"el juego del pedido ('{game_path}') no es el de esta instancia de MO2 ('{data.parent}')"
        return None

    async def lanzar(self, pedido: PedidoDePandora) -> tuple[bytes, bytes, int]:
        # Se repite lo que el servicio ya miró: entre las dos cosas pudo pasar la espera del lock.
        motivo = await asyncio.to_thread(self.motivo_para_no_lanzar, pedido.exe, pedido.game_path)
        if motivo is not None:
            raise RuntimeError(f"{motivo}: Pandora no se lanza")
        # El worker re-verifica los dos hashes desde adentro de la vista de MO2.
        exe_sha256 = await asyncio.to_thread(_sha256_de, pedido.exe)
        settings_sha256 = await asyncio.to_thread(_sha256_de, ruta_de_settings(pedido.exe))
        expected_plugins = await self._expected_plugins()
        challenge = await asyncio.to_thread(
            build_attestation_challenge,
            data_root=self._data_root,
            mods_dir=self._mods_dir,
            profile=self._profile,
            physical_data_dir=self._virtual_data_dir,
        )
        job = VfsJob.create(
            instance_id=self._instance_id,
            profile=self._profile,
            tool_id="pandora",
            payload={
                "pandora_exe": str(pedido.exe),
                "exe_sha256": exe_sha256,
                "settings_sha256": settings_sha256,
                "output_path": str(pedido.salida),
                "expected_plugins": expected_plugins,
            },
            timeout_seconds=pedido.timeout,
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=(pedido.salida,),
        )
        try:
            resultado = await self._broker.submit(
                job,
                challenge=challenge,
                data_root=self._data_root,
                mods_dir=self._mods_dir,
                install_root=self._install_root,
                virtual_data_dir=self._virtual_data_dir,
            )
        except VfsJobTimeoutError as exc:
            # Encadenada: si el broker no pudo probar el final, el veto de rollback viaja en la causa.
            raise TimeoutError(str(exc)) from exc
        # Sin veto a propósito: ``submit`` solo entrega un resultado con el Job del worker ya vacío.
        if resultado.tool_result.get("pandora_failure_kind") == "timeout":
            raise TimeoutError(resultado.message)
        if resultado.exit_code is None:
            raise RuntimeError(resultado.message or "el worker de Pandora terminó sin código de salida")
        return resultado.stdout.encode(), resultado.stderr.encode(), resultado.exit_code

    async def _expected_plugins(self) -> list[JsonValue]:
        """Los plugins habilitados que el worker exige ver en ``Data``, con la misma lectura que LOOT."""
        plugins_txt = self._data_root / "profiles" / self._profile / "plugins.txt"
        try:
            return list(
                await asyncio.to_thread(read_enabled_plugins, plugins_txt, game_data_dir=self._virtual_data_dir)
            )
        except VfsAttestationError as exc:
            raise RuntimeError(f"no se pudieron leer los plugins habilitados del perfil: {exc}") from exc


class VfsRequiredPandoraLanzador:
    """Guardia: se pidió correr dentro de MO2 y no se puede. No lanza nada ni cae a standalone."""

    def __init__(self, motivo: str) -> None:
        self._motivo = motivo

    def motivo_para_no_lanzar(self, exe: pathlib.Path, game_path: pathlib.Path) -> str | None:
        del exe, game_path
        return self._motivo

    async def lanzar(self, pedido: PedidoDePandora) -> tuple[bytes, bytes, int]:
        del pedido
        raise RuntimeError(self._motivo)


def resolve_pandora_lanzador(
    *,
    backend: object,
    broker: VfsBrokerProtocol | None,
    instance_id: str | None,
    profile: str | None,
    data_root: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    install_root: pathlib.Path | None,
    virtual_data_dir: pathlib.Path | None,
) -> BrokeredPandoraLanzador | VfsRequiredPandoraLanzador | None:
    """``None`` = standalone, y solo si se pidió. Cualquier otra cosa es el lanzador brokered o la guardia."""
    solicitado = backend.strip().casefold() if isinstance(backend, str) else backend
    if solicitado == PANDORA_BACKEND_STANDALONE:
        return None
    if solicitado != PANDORA_BACKEND_BROKERED:
        return _guardia(f"pandora_backend = {backend!r} no es válido: usá 'standalone' o 'brokered'")
    if not _CONTENCION_PANDORA_VERIFICADA:
        return _guardia(_MOTIVO_DE_LA_BARRERA)
    if (
        broker is None
        or not instance_id
        or not profile
        or data_root is None
        or mods_dir is None
        or install_root is None
        or virtual_data_dir is None
    ):
        return _guardia("no se pudo identificar la instancia de MO2 o el juego: Pandora no se lanza fuera de MO2")
    return BrokeredPandoraLanzador(
        broker=broker,
        instance_id=instance_id,
        profile=profile,
        data_root=data_root,
        mods_dir=mods_dir,
        install_root=install_root,
        virtual_data_dir=virtual_data_dir,
    )


def _guardia(motivo: str) -> VfsRequiredPandoraLanzador:
    logger.error("Pandora bajo MO2 no disponible: %s", motivo)
    return VfsRequiredPandoraLanzador(motivo)


__all__ = [
    "PANDORA_BACKEND_BROKERED",
    "PANDORA_BACKEND_STANDALONE",
    "BrokeredPandoraLanzador",
    "VfsRequiredPandoraLanzador",
    "resolve_pandora_lanzador",
]
