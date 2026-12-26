"""BodySlide bajo MO2/USVFS (PR 2c-2b): el lanzador brokered.

Forma de ``brokered_synthesis``: un selector explícito de backend (``standalone`` |
``brokered``), sin fallback, y un guard que falla cerrado. A diferencia de Synthesis, acá no
hay un runner paralelo: el backend brokered es solo un **lanzador** que se inyecta en el
``BodySlideRunner``. Journal, siembra, restauración y veredicto siguen siendo una sola
implementación (``bodyslide_lanzador``).

Propiedad: *solo el fence del broker convierte ``LANZADO`` en ``TERMINAL``*. ``submit``
devuelve solo después de ``worker_exit`` con el Job vacío; cualquier excepción que vete el
rollback (``exception_forbids_rollback``: teardown fallido, bridge perdido —el broker corta a
~30 s, sin esperar el plazo del build—, timeout sin terminalidad) es
:class:`TerminalidadDesconocidaError` y el runner no restaura. La salida de ese HOLD es del
operador (``--mode bodyslide-recovery``).

**Activo (Activación, PR C):** el único sitio productivo que llama a :func:`resolve_bodyslide_lanzador`
es el registry (ancla AST en ``tests/test_brokered_bodyslide.py``). Si se baja la barrera
``bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA``, recibe la guardia fail-closed.
El censo de procesos (D8) lo hace el runner, no el lanzador. Desde 2d-2c-2a el destino brokered
es el staging de la corrida (2d-1), hermano de ``mods/`` y fuera del ``Data`` virtual; el worker
lo deriva con el ``run_id`` del pedido.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import pathlib
from typing import NoReturn, Protocol

from sky_claw.app.db.rollback_veto import exception_forbids_rollback
from sky_claw.app.security.links import link_kind_and_identity_or_raise
from sky_claw.local.mo2.ganadores import CAPA_OVERWRITE, GanadoresError, _coincidencias_de_mod, _es_carpeta_propia
from sky_claw.local.mo2.vfs_attestation import (
    VfsAttestationChallenge,
    VfsAttestationError,
    build_attestation_challenge,
    read_enabled_mods,
    read_enabled_plugins,
)
from sky_claw.local.mo2.vfs_broker import VfsJobTimeoutError
from sky_claw.local.mo2.vfs_contracts import BODYSLIDE_EXECUTABLE_NAMES, JsonValue, VfsJob, VfsJobResult
from sky_claw.local.tools.bodyslide_binarios import es_hash_atestiguado, motivo_del_exe_no_apto
from sky_claw.local.tools.bodyslide_journal import ARCHIVOS_JOURNALEADOS
from sky_claw.local.tools.bodyslide_lanzador import (
    NOMBRE_DEL_LOG,
    PedidoDeLanzamiento,
    SalidaDelLanzamiento,
    TerminalidadDesconocidaError,
)

logger = logging.getLogger(__name__)

BODYSLIDE_BACKEND_STANDALONE = "standalone"
BODYSLIDE_BACKEND_BROKERED = "brokered"
_BACKENDS_VALIDOS: frozenset[str] = frozenset({BODYSLIDE_BACKEND_STANDALONE, BODYSLIDE_BACKEND_BROKERED})

_MOTIVO_DEL_HOLD = (
    "la barrera _CONTENCION_BODYSLIDE_VERIFICADA está baja: construir con BodySlide no está habilitado en esta "
    "versión. No se lanza nada y no hay fallback a standalone."
)

_BLOQUE = 1024 * 1024


class VfsBrokerProtocol(Protocol):
    async def submit(
        self,
        job: VfsJob,
        *,
        challenge: VfsAttestationChallenge,
        data_root: pathlib.Path | None = None,
        mods_dir: pathlib.Path | None = None,
        install_root: pathlib.Path | None = None,
        virtual_data_dir: pathlib.Path,
        overwrite_mod: str | None = None,
    ) -> VfsJobResult: ...


def _sha256_de(ruta: pathlib.Path) -> str:
    hasher = hashlib.sha256()
    with ruta.open("rb") as archivo:
        while bloque := archivo.read(_BLOQUE):
            hasher.update(bloque)
    return hasher.hexdigest()


def _fallo_del_worker(resultado: VfsJobResult) -> NoReturn:
    """Traduce un fallo TIPADO del worker. Todos prueban terminalidad: el worker lo reportó."""
    tipo = resultado.tool_result.get("bodyslide_failure_kind")
    mensaje = resultado.message or f"el worker de BodySlide falló ({tipo})"
    if tipo == "timeout":
        raise TimeoutError(mensaje)
    raise RuntimeError(f"[{tipo}] {mensaje}")


def _relativa(hijo: pathlib.Path, padre: pathlib.Path) -> pathlib.PurePath | None:
    """Ruta de ``hijo`` relativa a ``padre`` sin distinguir mayúsculas (Windows), o ``None`` si no está adentro."""
    h = os.path.normcase(os.path.normpath(os.path.abspath(hijo)))
    p = os.path.normcase(os.path.normpath(os.path.abspath(padre)))
    try:
        if os.path.commonpath([h, p]) != p:
            return None
    except ValueError:  # unidades distintas en Windows
        return None
    # Con la grafía de ``hijo``: esta ruta también se le muestra al operador.
    return pathlib.PurePath(os.path.relpath(os.path.abspath(hijo), os.path.abspath(padre)))


def _ubicar_en_el_overlay(
    exe: pathlib.Path, *, mods_dir: pathlib.Path, virtual_data_dir: pathlib.Path
) -> tuple[str | None, pathlib.PurePath]:
    """``(mod que trae a BodySlide, su carpeta relativa a Data)``. El mod es ``None`` si está en el ``Data`` físico.

    ``ValueError``: un exe fuera de los dos no tiene ruta en el overlay.
    """
    en_mods = _relativa(exe.parent, mods_dir)
    if en_mods is not None and en_mods.parts and en_mods.parts[0] != os.curdir:
        return en_mods.parts[0], pathlib.PurePath(*en_mods.parts[1:])
    en_data = _relativa(exe.parent, virtual_data_dir)
    if en_data is None:
        raise ValueError(
            f"el ejecutable de BodySlide '{exe}' no está dentro de un mod de '{mods_dir}' "
            f"ni del Data '{virtual_data_dir}'"
        )
    return None, en_data


class BrokeredBodySlideLanzador:
    """Lanzador que pide el spawn al broker USVFS con ``tool_id="bodyslide"``."""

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
        overwrite_mod: str | None = None,
    ) -> None:
        if not instance_id.strip():
            raise ValueError("BodySlide brokered requiere instance_id no vacío")
        if not profile.strip():
            raise ValueError("BodySlide brokered requiere un perfil MO2 explícito")
        self._broker = broker
        self._instance_id = instance_id.strip()
        self._profile = profile
        self._data_root = data_root
        self._mods_dir = mods_dir
        self._install_root = install_root
        self._virtual_data_dir = virtual_data_dir
        self._overwrite_mod = overwrite_mod

    @property
    def _modlist(self) -> pathlib.Path:
        return self._data_root / "profiles" / self._profile / "modlist.txt"

    def motivo_de_entorno_invalido(self, exe: pathlib.Path) -> str | None:
        """:func:`motivo_de_entorno_invalido` para lanzar *exe* con el entorno de este lanzador. Bloqueante."""
        return motivo_de_entorno_invalido(
            exe=exe,
            mods_dir=self._mods_dir,
            data_root=self._data_root,
            modlist=self._modlist,
            overwrite_mod=self._overwrite_mod,
            virtual_data_dir=self._virtual_data_dir,
        )

    def rutas_del_log(self, exe: pathlib.Path) -> tuple[pathlib.Path, ...]:
        """Dónde puede dejar o editar BodySlide su log bajo USVFS (hallazgo A del seco del rig N1).

        USVFS crea un archivo nuevo en el ``overwrite`` (o en el mod forzado como overwrite) y edita
        en su lugar el que ya existe en un mod habilitado o en el ``Data`` físico. Por eso se declaran
        todas: al lado del exe, la misma ruta relativa en cada mod HABILITADO del perfil y en el mod
        forzado, en el ``overwrite`` y en el ``Data``. Un mod deshabilitado no se expone al perfil y
        no es candidato (review Codex #1139). El runner atribuye solo si cambió exactamente una.

        ``ValueError`` (no se lanza): un exe que no está dentro de un mod ni del ``Data`` no tiene
        ruta relativa que enumerar, y sin el ``modlist.txt`` no se sabe qué mods expone USVFS.
        """
        carpeta = exe.parent
        _mod, relativa = _ubicar_en_el_overlay(exe, mods_dir=self._mods_dir, virtual_data_dir=self._virtual_data_dir)
        try:
            habilitados = read_enabled_mods(self._modlist)
        except VfsAttestationError as exc:
            raise ValueError(f"no se pueden enumerar los mods del perfil '{self._profile}': {exc}") from exc
        mods = list(habilitados)
        if self._overwrite_mod is not None:
            mods.append(self._overwrite_mod)
        candidatas = [carpeta / NOMBRE_DEL_LOG]
        candidatas.extend(self._mods_dir / mod / relativa / NOMBRE_DEL_LOG for mod in mods)
        candidatas.append(self._data_root / "overwrite" / relativa / NOMBRE_DEL_LOG)
        candidatas.append(self._virtual_data_dir / relativa / NOMBRE_DEL_LOG)
        unicas: dict[str, pathlib.Path] = {}
        for ruta in candidatas:
            unicas.setdefault(os.path.normcase(os.path.normpath(os.path.abspath(ruta))), ruta)
        return tuple(unicas.values())

    async def _expected_plugins(self) -> list[JsonValue]:
        """Plugins habilitados del perfil que el worker exige visibles (C2), con la lectura de LOOT y DynDOLOD.

        Sin la lista completa no hay prueba de visibilidad y el job no se arma. El error es común: no se
        lanzó nada, así que el runner restaura la config que sembró.
        """
        plugins_txt = self._data_root / "profiles" / self._profile / "plugins.txt"
        try:
            plugins = await asyncio.to_thread(read_enabled_plugins, plugins_txt, game_data_dir=self._virtual_data_dir)
        except VfsAttestationError as exc:
            raise RuntimeError(
                f"no se pudieron leer los plugins habilitados del perfil ({exc}): BodySlide no se lanza"
            ) from exc
        return list(plugins)

    def _payload(
        self, pedido: PedidoDeLanzamiento, exe_sha256: str, expected_plugins: list[JsonValue]
    ) -> dict[str, JsonValue]:
        return {
            "expected_plugins": expected_plugins,
            "bodyslide_exe": str(pedido.exe),
            "exe_sha256": exe_sha256,
            "group": pedido.group,
            "target": pedido.target,
            "run_id": pedido.run_id,
            "preset": pedido.preset,
            "preset_verified": pedido.preset_verified,
            "build_morphs": pedido.build_morphs,
            "quiet_verified": pedido.quiet_verified,
        }

    async def lanzar(self, pedido: PedidoDeLanzamiento) -> SalidaDelLanzamiento:
        """Despacha el job. Ver la tabla de terminalidad en ``bodyslide_lanzador``."""
        if pedido.exe.name.casefold() not in BODYSLIDE_EXECUTABLE_NAMES:
            raise RuntimeError(f"ejecutable incompatible con BodySlide brokered: {pedido.exe.name}")
        if pedido.run_id is None:
            # 2d-2c-2a: el destino brokered es siempre el staging de
            # la corrida. Sin run_id el worker no puede derivarlo: error común, no se lanzó nada.
            raise RuntimeError("BodySlide brokered exige el staging de la corrida (run_id): no se lanza")
        # D7: archivo regular, sin enlaces y con un solo enlace físico; y el entorno que se validó al resolver
        # (mod scratch, Data del juego, config sin tapar) sigue siendo el mismo: la aprobación del operador puede tardar.
        motivo = await asyncio.to_thread(motivo_del_exe_no_apto, pedido.exe)
        if motivo is None:
            motivo = await asyncio.to_thread(self.motivo_de_entorno_invalido, pedido.exe)
        if motivo is not None:
            raise RuntimeError(f"{motivo}: BodySlide no se lanza")
        exe_sha256 = await asyncio.to_thread(_sha256_de, pedido.exe)
        # D7: el hash que viaja al worker (y que él re-verifica reteniendo el exe) tiene que ser uno
        # atestiguado. Se mira acá y no solo al resolver: el archivo pudo cambiar entre medio.
        if not es_hash_atestiguado(exe_sha256):
            raise RuntimeError(f"el binario de BodySlide no está atestiguado (sha256 {exe_sha256}): no se lanza")
        expected_plugins = await self._expected_plugins()
        challenge = await asyncio.to_thread(
            build_attestation_challenge,
            data_root=self._data_root,
            mods_dir=self._mods_dir,
            profile=self._profile,
            physical_data_dir=self._virtual_data_dir,
        )
        payload = self._payload(pedido, exe_sha256, expected_plugins)
        job = VfsJob.create(
            instance_id=self._instance_id,
            profile=self._profile,
            tool_id="bodyslide",
            payload=payload,
            timeout_seconds=float(pedido.timeout),
            expected_fingerprint=challenge.profile_fingerprint,
            mutation_targets=(pathlib.Path(pedido.target),),
        )
        try:
            resultado = await self._broker.submit(
                job,
                challenge=challenge,
                data_root=self._data_root,
                mods_dir=self._mods_dir,
                install_root=self._install_root,
                virtual_data_dir=self._virtual_data_dir,
                overwrite_mod=self._overwrite_mod,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # El broker marca con el veto toda excepción sin terminalidad probada (teardown fallido,
            # bridge perdido, timeout sin worker_exit). Esa es la única fuente de la decisión.
            if exception_forbids_rollback(exc):
                raise TerminalidadDesconocidaError(str(exc)) from exc
            if isinstance(exc, VfsJobTimeoutError):
                raise TimeoutError(str(exc)) from exc
            raise
        if "bodyslide_failure_kind" in resultado.tool_result:
            _fallo_del_worker(resultado)
        if resultado.exit_code is None:
            raise RuntimeError("el worker de BodySlide terminó sin código de salida")
        return SalidaDelLanzamiento(
            stdout=resultado.stdout.encode(),
            stderr=resultado.stderr.encode(),
            return_code=resultado.exit_code,
        )


class VfsRequiredBodySlideLanzador:
    """Guard fail-closed: se pidió el backend brokered y no está disponible. Jamás cae a standalone.

    Lanza un error común (no :class:`TerminalidadDesconocidaError`): no se lanzó nada, así que la
    terminalidad está probada y el runner restaura la config que sembró.
    """

    def __init__(self, reason: str) -> None:
        self._reason = reason

    @property
    def reason(self) -> str:
        return self._reason

    async def lanzar(self, pedido: PedidoDeLanzamiento) -> SalidaDelLanzamiento:
        del pedido
        raise RuntimeError(self._reason)

    def rutas_del_log(self, exe: pathlib.Path) -> tuple[pathlib.Path, ...]:
        """No lanza nada, así que no hay log nuevo: basta la ruta al lado del exe."""
        return (exe.parent / NOMBRE_DEL_LOG,)


def _normalizar_backend(valor: object) -> str | None:
    if isinstance(valor, str):
        normalizado = valor.strip().casefold()
        if normalizado in _BACKENDS_VALIDOS:
            return normalizado
    return None


def _guard(reason: str) -> VfsRequiredBodySlideLanzador:
    mensaje = f"BodySlide brokered no disponible: {reason}"
    logger.error("%s", mensaje)
    return VfsRequiredBodySlideLanzador(mensaje)


def _existe_o_falla(ruta: pathlib.Path) -> bool:
    """``True`` si hay algo en *ruta*. A diferencia de ``exists()``, un error de lectura no se toma por ausencia."""
    _tipo, identidad = link_kind_and_identity_or_raise(ruta)
    return identidad is not None


def _motivo_de_config_tapada(
    *,
    exe: pathlib.Path,
    mods_dir: pathlib.Path,
    data_root: pathlib.Path,
    virtual_data_dir: pathlib.Path,
    habilitados: tuple[str, ...],
    overwrite_mod: str | None,
) -> str | None:
    """Por qué BodySlide no leería la config que Sky-Claw prepara junto al exe, o ``None`` si la lee.

    El journal siembra y restaura ``ARCHIVOS_JOURNALEADOS`` en la carpeta del exe, pero bajo USVFS BodySlide
    usa la copia de la capa de mayor prioridad. Si es otra, no aplica el ganador elegido y escribe en un
    archivo que nadie restaura. Pasa si antes se construyó a mano desde MO2: los que faltan, BodySlide los crea
    en el ``overwrite`` (C4-3), que gana siempre, o en el mod scratch si está forzado (C4-4). Las capas se recorren de menor a
    mayor prioridad: si el mismo archivo está en varias, moverlo en ese orden deja el que hoy se usa.
    """
    try:
        mod, relativa = _ubicar_en_el_overlay(exe, mods_dir=mods_dir, virtual_data_dir=virtual_data_dir)
    except ValueError as exc:
        return str(exc)
    por_encima = habilitados
    if mod is not None:
        posiciones = _coincidencias_de_mod(habilitados, mod)
        if not posiciones:
            return f"el mod '{mod}', donde está BodySlide, no está habilitado en tu perfil de MO2: habilitalo"
        por_encima = habilitados[posiciones[-1] + 1 :]
    capas = [(nombre, mods_dir / nombre) for nombre in por_encima]
    capas.append((CAPA_OVERWRITE, data_root / CAPA_OVERWRITE))
    motivos: list[str] = []
    for nombre, raiz in capas:
        carpeta = raiz / relativa
        try:
            archivos = [archivo for archivo in ARCHIVOS_JOURNALEADOS if _existe_o_falla(carpeta / archivo)]
        except OSError as exc:
            return f"no se pudo comprobar si '{carpeta}' tapa la configuración de BodySlide: {exc}"
        if not archivos:
            continue
        if overwrite_mod is not None and _coincidencias_de_mod((nombre,), overwrite_mod):
            motivos.append(
                f"el mod '{overwrite_mod}' tapa la configuración de BodySlide ({', '.join(archivos)}): "
                "arrastralo arriba de todo en la lista de MO2"
            )
        else:
            motivos.append(
                f"hay otra copia de la configuración de BodySlide que tapa a la suya: mové {', '.join(archivos)} "
                f"de '{carpeta}' a '{exe.parent}' y, si ya están ahí, reemplazalos"
            )
    return "; ".join(motivos) or None


def motivo_de_entorno_invalido(
    *,
    exe: pathlib.Path,
    mods_dir: pathlib.Path,
    data_root: pathlib.Path,
    modlist: pathlib.Path,
    overwrite_mod: str | None,
    virtual_data_dir: pathlib.Path,
) -> str | None:
    """Por qué el entorno de la corrida no sirve, o ``None`` si sirve. Bloqueante.

    El mod scratch tiene que existir como carpeta propia: con un enlace, lo que escriba BodySlide caería
    fuera de la instancia. Además MO2 2.5.2 lo tiene que aceptar como carpeta de escritura
    (``OrganizerCore::fileMapping``): exige que esté habilitado y compara el nombre letra por letra con el
    de la carpeta en disco. Si no, abre una ventana de error, no lanza nada y la instancia termina en
    cuarentena (AC-1 del rig, 2026-12-25). El ``Data`` del juego tiene que existir, y ninguna otra capa puede
    tapar la config de BodySlide (:func:`_motivo_de_config_tapada`). Se mira al resolver el runner y otra vez
    en ``lanzar``: entre las dos puede pasar la aprobación del operador.
    """
    if overwrite_mod is not None:
        try:
            existe = _es_carpeta_propia(mods_dir / overwrite_mod, etiqueta=f"el mod '{overwrite_mod}'")
            nombres_en_disco = os.listdir(mods_dir) if existe else []
        except (GanadoresError, OSError) as exc:
            return str(exc)
        if not existe:
            return (
                f"falta el mod '{overwrite_mod}' en la instancia MO2: crealo vacío para que lo que escriba "
                "BodySlide no caiga en el overwrite, y habilitalo"
            )
        if overwrite_mod not in nombres_en_disco:
            return (
                f"la carpeta del mod '{overwrite_mod}' está escrita con otras mayúsculas y MO2 no la acepta: "
                "renombrá el mod en MO2 exactamente así"
            )
    try:
        habilitados = read_enabled_mods(modlist)
    except VfsAttestationError as exc:
        cual = "de BodySlide" if overwrite_mod is None else f"'{overwrite_mod}'"
        return f"no se pudo comprobar si el mod {cual} está habilitado: {exc}"
    if overwrite_mod is not None and not _coincidencias_de_mod(habilitados, overwrite_mod):
        return (
            f"el mod '{overwrite_mod}' no está habilitado en tu perfil de MO2 ('{modlist}'): actualizá la "
            "lista de MO2 (F5) y habilitalo"
        )
    if not virtual_data_dir.is_dir():
        return f"no existe la carpeta Data del juego ({virtual_data_dir}): revisá la ruta de Skyrim en la config"
    return _motivo_de_config_tapada(
        exe=exe,
        mods_dir=mods_dir,
        data_root=data_root,
        virtual_data_dir=virtual_data_dir,
        habilitados=habilitados,
        overwrite_mod=overwrite_mod,
    )


def resolve_bodyslide_lanzador(
    *,
    backend: object,
    broker: VfsBrokerProtocol | None,
    instance_id: str | None,
    profile: str | None,
    data_root: pathlib.Path | None,
    mods_dir: pathlib.Path | None,
    install_root: pathlib.Path | None,
    virtual_data_dir: pathlib.Path | None,
    overwrite_mod: str | None = None,
) -> BrokeredBodySlideLanzador | VfsRequiredBodySlideLanzador | None:
    """Resuelve el lanzador según el selector explícito.

    * ``standalone`` → ``None``: el runner usa ``LanzadorStandalone``.
    * ``brokered`` → :class:`BrokeredBodySlideLanzador` si la barrera está levantada y todo es
      válido; si no, :class:`VfsRequiredBodySlideLanzador`.
    * cualquier otro valor → :class:`VfsRequiredBodySlideLanzador` (jamás fallback).
    """
    # La barrera se lee en cada resolución: es la del servicio, una sola para toda la tool.
    from sky_claw.local.tools import bodyslide_service

    solicitado = _normalizar_backend(backend)
    if solicitado == BODYSLIDE_BACKEND_STANDALONE:
        return None
    if solicitado != BODYSLIDE_BACKEND_BROKERED:
        return _guard(f"el backend {backend!r} no es válido ('standalone' | 'brokered'); no hay fallback.")
    if not bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA:
        # Estado normal mientras la barrera esté baja: la app resuelve el runner en cada pedido,
        # así que no se registra como error.
        logger.debug("BodySlide brokered no disponible: %s", _MOTIVO_DEL_HOLD)
        return VfsRequiredBodySlideLanzador(f"BodySlide brokered no disponible: {_MOTIVO_DEL_HOLD}")
    if broker is None:
        return _guard("falta el VfsExecutionBroker; no se degrada a standalone.")
    if not isinstance(instance_id, str) or not instance_id.strip():
        return _guard("falta un instance_id válido.")
    if not isinstance(profile, str) or not profile.strip():
        return _guard("falta el perfil MO2 explícito.")
    if data_root is None or mods_dir is None or install_root is None or virtual_data_dir is None:
        return _guard("faltan las raíces de MO2 (data_root, mods_dir, install_root, Data virtual).")
    return BrokeredBodySlideLanzador(
        broker=broker,
        instance_id=instance_id,
        profile=profile,
        data_root=data_root,
        mods_dir=mods_dir,
        install_root=install_root,
        virtual_data_dir=virtual_data_dir,
        overwrite_mod=overwrite_mod,
    )


__all__ = [
    "BODYSLIDE_BACKEND_BROKERED",
    "BODYSLIDE_BACKEND_STANDALONE",
    "BrokeredBodySlideLanzador",
    "VfsRequiredBodySlideLanzador",
    "resolve_bodyslide_lanzador",
]
