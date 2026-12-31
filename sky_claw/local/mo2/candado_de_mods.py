"""El candado de ``mods/``: lo toman los que cambian mods y también LOOT, que los lee.

LOOT mira los mods al arrancar y recién al final escribe el orden. Si en el medio alguien activa, instala o
quita uno, el resultado describe un perfil que ya no existe: la corrida se descarta y el orden de carga
queda reservado hasta que una persona lo recupera.

La propiedad: *el candado solo protege si TODOS los que cambian mods lo toman*, o ya tienen la reserva
``load-order``, que LOOT también toma (Grass Cache). Quien no puede tomarlo no cambia nada.

Es el recurso que ``install_mod_from_archive`` ya tomaba sobre ``mods/`` (T-31), así que LOOT tampoco arranca
con una instalación a medio copiar. Orden de adquisición: este candado y después la reserva
(``docs/design/specs/load-order-coordination.md``).

Ancla: ``tests/test_candado_de_mods.py`` (censo por AST de quienes cambian mods y los caminos reales).
"""

from __future__ import annotations

import contextlib
import pathlib
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING

from sky_claw.app.db.locks import DEFAULT_LOCK_TTL_SECONDS, LockAcquisitionError, LockInfo, LockLeaseLostError

if TYPE_CHECKING:
    from sky_claw.app.db.locks import DistributedLockManager

#: La lease se renueva sola mientras el bloque corre: el TTL solo decide cuánto queda trabado si Sky-Claw se
#: cierra de golpe. Por eso es el de los rituales y no la hora de los instaladores.
_TTL_SEGUNDOS = DEFAULT_LOCK_TTL_SECONDS

MODS_OCUPADOS = (
    "LOOT está ordenando o hay otro cambio de mods en curso: esperá a que termine y volvé a pedirlo. "
    f"Si Sky-Claw se cerró de golpe, se destraba solo en {_TTL_SEGUNDOS / 60:.0f} minutos."
)
SIN_CANDADO = (
    "Esta sesión no puede saber si LOOT está ordenando (falta el candado de mods): reiniciá Sky-Claw y volvé a pedirlo."
)


class CandadoDeModsError(LockAcquisitionError):
    """No se pudo tomar el candado de ``mods/``: el bloque no corrió. El mensaje es para el usuario."""


@contextlib.asynccontextmanager
async def candado_de_mods(
    lock_manager: DistributedLockManager | None, mods_dir: pathlib.Path
) -> AsyncGenerator[LockInfo | None, None]:
    """Mientras corre el bloque, nadie más cambia los mods de ``mods_dir`` ni LOOT los ordena.

    Reentrante dentro de la misma tarea. Sin gestor falla cerrado: correr sin candado dejaría a un
    camino cambiando mods en medio de un sort sin que nadie lo note.
    """
    from sky_claw.local.tools_installer import bajo_lock_de_instalacion, install_lock_resource_id

    recurso = install_lock_resource_id(mods_dir)
    if lock_manager is None:
        raise CandadoDeModsError(recurso, "", SIN_CANDADO)
    async with contextlib.AsyncExitStack() as pila:
        try:
            lease = await pila.enter_async_context(bajo_lock_de_instalacion(lock_manager, recurso, _TTL_SEGUNDOS))
        except LockAcquisitionError as exc:
            raise CandadoDeModsError(recurso, exc.agent_id, MODS_OCUPADOS) from exc
        yield lease


async def exigir_candado_propio(
    lock_manager: DistributedLockManager, mods_dir: pathlib.Path, lease: LockInfo | None
) -> None:
    """Comprueba la adquisición original antes de publicar, revertir o dar visibilidad a una salida."""
    from sky_claw.local.tools_installer import install_lock_resource_id

    recurso = install_lock_resource_id(mods_dir)
    actual = await lock_manager.get_lock_info(recurso)
    if (
        lease is None
        or lease.resource_id != recurso
        or actual is None
        or actual.resource_id != recurso
        or actual.agent_id != lease.agent_id
        or actual.acquired_at != lease.acquired_at
        or actual.is_expired
    ):
        raise LockLeaseLostError("No se conserva el candado original de los mods.")
