from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import pathlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import aiofiles
import aiohttp
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from sky_claw.app.security.network_gateway import (
    NetworkGateway,
    NetworkGatewayTimeoutError,
)
from sky_claw.app.security.path_validator import (
    PathViolationError,
    assert_safe_component,
    safe_join,
)
from sky_claw.config import (
    NEXUS_DOWNLOAD_CHUNK_SIZE,
    NEXUS_DOWNLOAD_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

_NEXUS_API_BASE = "https://api.nexusmods.com/v1"

#: Techo absoluto de respaldo para :meth:`NexusDownloader.download` cuando la
#: API no publicó ``size_bytes`` (0): sin él, metadata rota = streaming sin
#: límite hasta el timeout total (600 s), llenando el disco de staging. Es el
#: hermano de ``tools_installer._GITHUB_ASSET_MAX_BYTES``; cuando el size SÍ
#: está publicado rige el declarado (más estricto) y este techo nunca aplica.
#: Nexus sirve files de varios GB legítimos: 4 GiB solo muerde cuerpos sin
#: tamaño declarado (metadata rota), no archivos grandes con metadata sana.
_NEXUS_FALLBACK_MAX_BYTES = 4 * 1024 * 1024 * 1024

#: Sufijo del archivo mientras baja. La carpeta de descargas suele ser la que MO2 vigila (rig 2026-12-07, F5): con el
#: nombre final, MO2 listaría un archivo a medio bajar y se podría instalar. MO2 no lista ``.part``.
_SUFIJO_PARCIAL = ".part"

ProgressCallback = Callable[["DownloadProgress"], Awaitable[None]] | None


class DownloadError(Exception):
    pass


class HashValidationError(DownloadError):
    """Error de validación de hash (MD5 o SHA256)."""

    pass


# Alias para compatibilidad hacia atrás
MD5ValidationError = HashValidationError


class PremiumRequiredError(DownloadError):
    pass


class DownloadSizeLimitError(DownloadError):
    """La descarga excedió un límite de bytes (size declarado o techo de respaldo).

    Se clasifica por TIPO en :func:`_should_retry_nexus`, nunca parseando el
    texto del mensaje: el mensaje inserta el ``file_name`` externo (validado
    solo como componente de ruta seguro), e inferir reintentabilidad del
    string hacía que un nombre legítimo con ``429``/``502``/``503``/``timeout``
    convirtiera este abort no recuperable en hasta 5 intentos del mismo
    tráfico descontrolado (review del PR #445). Un techo excedido no se
    arregla reintentando.
    """


class MalformedDownloadUrlError(DownloadError):
    """La URL del CDN no puede parsearse y reintentar no puede corregirla."""

    pass


@dataclass(frozen=True, slots=True)
class FileInfo:
    """Metadata for a Nexus file, fetched before the actual download.

    Attributes:
        nexus_id: Nexus Mods numeric mod ID.
        file_id: Nexus Mods numeric file ID.
        file_name: Original filename on Nexus.
        size_bytes: Expected file size in bytes (0 when unknown).
        md5: MD5 hex-digest provided by the Nexus API (empty string when absent).
        sha256: SHA256 hex-digest for local integrity verification (64 chars hex, empty when absent).
        download_url: CDN URL for the actual file bytes.
    """

    nexus_id: int
    file_id: int
    file_name: str
    size_bytes: int
    md5: str
    sha256: str = ""  # NUEVO: Para integridad local (64 chars hex)
    download_url: str = ""


def validate_sha256_format(hash_str: str) -> bool:
    """Valida formato de hash SHA256 (64 chars hex).

    Args:
        hash_str: String a validar como hash SHA256.

    Returns:
        True si el string es un hash SHA256 válido (64 caracteres hexadecimales).
    """
    if len(hash_str) != 64:
        return False
    return all(c in "0123456789abcdefABCDEF" for c in hash_str)


@dataclass
class DownloadProgress:
    """Mutable progress snapshot passed to the optional progress callback.

    Attributes:
        file_name: Filename being downloaded.
        total_bytes: Expected total size (0 when unknown).
        downloaded_bytes: Bytes received so far.
    """

    file_name: str
    total_bytes: int
    downloaded_bytes: int = 0

    @property
    def percent(self) -> float:
        """Return download completion as a value in ``[0.0, 100.0]``."""
        if self.total_bytes == 0:
            return 0.0
        return min((self.downloaded_bytes / self.total_bytes) * 100, 100.0)


_ESCAPE_PERCENT_VALIDO = re.compile(r"%[0-9A-Fa-f]{2}")


def _quote_path_preservando_escapes(path: str) -> str:
    """Percent-encode del path de descarga SIN doblar escapes ``%HH`` ya válidos.

    El CDN de Nexus sirve el path crudo (espacios, paréntesis) pero también
    puede incluir escapes pre-existentes (p.ej. ``%20``) en la misma URL.
    ``quote`` solo doblaría esos escapes (``%20`` → ``%2520``), rompiendo la
    firma. Esta función encodea los segmentos sin escapes y preserva los
    ``%HH`` válidos tal cual; un ``%`` literal (no escape) se encodea a
    ``%25`` (hallazgo de review del PR #442).
    """
    partes: list[str] = []
    pos = 0
    for match in _ESCAPE_PERCENT_VALIDO.finditer(path):
        partes.append(quote(path[pos : match.start()], safe="/"))
        partes.append(match.group(0))
        pos = match.end()
    partes.append(quote(path[pos:], safe="/"))
    return "".join(partes)


def _should_retry_nexus(exc: BaseException) -> bool:
    """Determina si la excepción justifica un reintento (Network drop, 429, Hash mismatch).

    Un exceso de tamaño (declarado o techo de respaldo) NUNCA se reintenta: se
    clasifica por tipo antes que el parseo de texto de ``DownloadError``,
    porque el mensaje inserta el ``file_name`` externo y un nombre legítimo
    con ``429``/``502``/``503``/``timeout`` lo habría hecho parecer
    transitorio (review del PR #445).
    """
    if isinstance(exc, (DownloadSizeLimitError, MalformedDownloadUrlError)):
        return False
    if isinstance(
        exc,
        (
            aiohttp.ClientConnectionError,
            asyncio.TimeoutError,
            OSError,
            MD5ValidationError,
            # F5b: gateway.request traduce los timeouts de red a este tipo; se
            # reintenta igual que un asyncio.TimeoutError crudo.
            NetworkGatewayTimeoutError,
        ),
    ):
        return True
    if isinstance(exc, aiohttp.ClientResponseError):
        # Reintentar explícitamente en Rate Limits (429) y errores del servidor Nexus (5xx)
        return exc.status == 429 or exc.status >= 500
    if isinstance(exc, DownloadError):
        msg = str(exc).lower()
        return "429" in msg or "502" in msg or "503" in msg or "timeout" in msg
    return False


def _log_retry(retry_state) -> None:
    logger.warning(
        "Falla en Nexus (Intento %d/5). Reintentando en %.1fs... Motivo: %s",
        retry_state.attempt_number,
        retry_state.next_action.sleep,
        repr(retry_state.outcome.exception()),
    )


class NexusDownloader:
    def __init__(
        self,
        api_key: str,
        gateway: NetworkGateway,
        staging_dir: pathlib.Path,
        chunk_size: int = NEXUS_DOWNLOAD_CHUNK_SIZE,
        timeout: int = NEXUS_DOWNLOAD_TIMEOUT_SECONDS,
        game_domain: str = "skyrimspecialedition",
        file_info_retry_wait=None,
        download_retry_wait=None,
    ) -> None:
        import random

        self._api_key = api_key
        self._gateway = gateway
        self._staging_dir = staging_dir
        self._chunk_size = chunk_size
        self._timeout = timeout
        self._game_domain = game_domain
        self._semaphore = asyncio.Semaphore(5)
        self._random = random
        # Retry wait strategies; override in tests to avoid real sleeps
        self._file_info_retry_wait = (
            file_info_retry_wait if file_info_retry_wait is not None else wait_exponential(multiplier=2, min=2, max=60)
        )
        self._download_retry_wait = (
            download_retry_wait if download_retry_wait is not None else wait_exponential(multiplier=4, min=5, max=120)
        )

    @property
    def staging_dir(self) -> pathlib.Path:
        return self._staging_dir

    @property
    def timeout(self) -> int:
        return self._timeout

    async def list_files(
        self,
        nexus_id: int,
        session: aiohttp.ClientSession,
    ) -> list[dict[str, Any]]:
        """Lista cruda de ``files.json`` del mod (para selección por nombre/categoría).

        Mismo retry/authorize/headers/errores que el bloque ``file_id is None``
        de :meth:`get_file_info`, pero devuelve TODOS los files en vez de elegir
        el primary — el caller decide (p.ej. Address Library publica archivos
        MAIN separados para SE 1.5.x y AE 1.6.x).
        """
        result: list[dict[str, Any]] = []
        async for attempt in AsyncRetrying(
            wait=self._file_info_retry_wait,
            stop=stop_after_attempt(5),
            retry=retry_if_exception(_should_retry_nexus),
            before_sleep=_log_retry,
            reraise=True,
        ):
            with attempt:
                async with self._semaphore:
                    # Añadir jitter para evitar Thundering Herd
                    await asyncio.sleep(self._random.uniform(0.1, 0.5))

                    headers = {"apikey": self._api_key, "Accept": "application/json"}
                    meta_timeout = aiohttp.ClientTimeout(total=30)

                    files_url = f"{_NEXUS_API_BASE}/games/{self._game_domain}/mods/{nexus_id}/files.json"
                    # F5b: gateway.request() re-autoriza cada redirect y elimina la
                    # apikey en saltos cross-host (session.get crudo no hacía ninguna
                    # de las dos).
                    # REGLA DE SEGURIDAD (auditoría del blueprint CS): la apikey vive
                    # en headers (`request_info.headers` de aiohttp). NUNCA loguear
                    # ni incluir `request_info`/`exc.headers` en mensajes de error de
                    # esta capa — los DownloadError de abajo son genéricos a propósito.
                    resp = await self._gateway.request("GET", files_url, session, headers=headers, timeout=meta_timeout)
                    try:
                        if resp.status in (401, 403):
                            raise DownloadError("Invalid or missing Nexus API key")
                        if resp.status == 404:
                            raise DownloadError(f"Mod {nexus_id} not found")
                        resp.raise_for_status()  # Dispara ClientResponseError en 429 para activar el reintento
                        files_data = await resp.json()
                    finally:
                        resp.release()

                    result = files_data.get("files", [])
        return result

    # Aplicamos Exponential Backoff. Empieza en 2s, sube hasta 60s, max 5 intentos.
    async def get_file_info(
        self,
        nexus_id: int,
        file_id: int | None,
        session: aiohttp.ClientSession,
    ) -> FileInfo:
        result: FileInfo
        async for attempt in AsyncRetrying(
            wait=self._file_info_retry_wait,
            stop=stop_after_attempt(5),
            retry=retry_if_exception(_should_retry_nexus),
            before_sleep=_log_retry,
            reraise=True,
        ):
            with attempt:
                async with self._semaphore:
                    # Añadir jitter para evitar Thundering Herd
                    await asyncio.sleep(self._random.uniform(0.1, 0.5))

                    headers = {"apikey": self._api_key, "Accept": "application/json"}
                    meta_timeout = aiohttp.ClientTimeout(total=30)

                    if file_id is None:
                        files_url = f"{_NEXUS_API_BASE}/games/{self._game_domain}/mods/{nexus_id}/files.json"
                        # F5b: egress por el gateway (re-auth de redirect + saneo de apikey).
                        resp = await self._gateway.request(
                            "GET", files_url, session, headers=headers, timeout=meta_timeout
                        )
                        try:
                            if resp.status in (401, 403):
                                raise DownloadError("Invalid or missing Nexus API key")
                            if resp.status == 404:
                                raise DownloadError(f"Mod {nexus_id} not found")
                            resp.raise_for_status()  # Dispara ClientResponseError en 429 para activar el reintento
                            files_data = await resp.json()
                        finally:
                            resp.release()

                        files_list = files_data.get("files", [])
                        if not files_list:
                            raise DownloadError(f"No files found for mod {nexus_id}")

                        primary_files = [f for f in files_list if f.get("is_primary")]
                        target_file = primary_files[0] if primary_files else files_list[-1]
                        file_id = target_file["file_id"]
                        if isinstance(target_file.get("file_id"), list):
                            file_id = target_file["file_id"][1]

                meta_url = f"{_NEXUS_API_BASE}/games/{self._game_domain}/mods/{nexus_id}/files/{file_id}.json"
                # F5b: egress por el gateway (re-auth de redirect + saneo de apikey).
                resp = await self._gateway.request("GET", meta_url, session, headers=headers, timeout=meta_timeout)
                try:
                    if resp.status == 401:
                        raise DownloadError("Invalid or missing Nexus API key")
                    if resp.status == 403:
                        raise DownloadError("Nexus API key does not have premium access")
                    if resp.status == 404:
                        raise DownloadError(f"File {file_id} not found for mod {nexus_id}")
                    resp.raise_for_status()
                    data = await resp.json()
                finally:
                    resp.release()

                size_bytes: int = int(data.get("size_in_bytes") or data.get("size", 0) * 1024)
                md5: str = str(data.get("md5") or "")

                # Security: strip path components from the API-supplied filename
                # so that "../../evil.dll" becomes "evil.dll" before storage in
                # FileInfo.  assert_safe_component then rejects control characters
                # and remaining separator-like constructs.
                raw_file_name: str = str(data.get("file_name", f"mod_{nexus_id}_file_{file_id}"))
                file_name: str = pathlib.Path(raw_file_name).name or raw_file_name
                try:
                    assert_safe_component(file_name, field="file_name")
                except PathViolationError as exc:
                    raise DownloadError(f"Nexus API returned unsafe filename {raw_file_name!r}: {exc}") from exc

                try:
                    download_url = await self._get_download_url(nexus_id, file_id, session)
                except PremiumRequiredError:
                    download_url = "FREE_FALLBACK"

                result = FileInfo(
                    nexus_id=nexus_id,
                    file_id=file_id,
                    file_name=file_name,
                    size_bytes=size_bytes,
                    md5=md5,
                    download_url=download_url,
                )
        return result

    # Backoff más agresivo para la descarga en sí.
    async def download(
        self,
        file_info: FileInfo,
        session: aiohttp.ClientSession,
        progress_cb: ProgressCallback = None,
    ) -> pathlib.Path:
        # Security: validate the filename before touching the filesystem.
        # Callers may construct FileInfo directly (bypassing get_file_info),
        # so this is the authoritative enforcement point.
        assert_safe_component(file_info.file_name, field="file_name")

        # Handle FREE_FALLBACK before the retry loop – no retry needed here
        async with self._semaphore:
            self._staging_dir.mkdir(parents=True, exist_ok=True)
            dest = safe_join(self._staging_dir, file_info.file_name)
            if file_info.download_url == "FREE_FALLBACK":
                return await self._handle_manual_fallback(file_info, dest, progress_cb)

        dest_result: pathlib.Path
        async for attempt in AsyncRetrying(
            wait=self._download_retry_wait,
            stop=stop_after_attempt(5),
            retry=retry_if_exception(_should_retry_nexus),
            before_sleep=_log_retry,
            reraise=True,
        ):
            with attempt:
                async with self._semaphore:
                    # Añadir jitter para evitar Thundering Herd
                    await asyncio.sleep(self._random.uniform(0.1, 0.5))

                    self._staging_dir.mkdir(parents=True, exist_ok=True)
                    dest = safe_join(self._staging_dir, file_info.file_name)
                    # Baja como <nombre>.part y toma su nombre recién validado: ver _SUFIJO_PARCIAL.
                    parcial = _ruta_parcial(self._staging_dir, file_info.file_name)

                progress = DownloadProgress(
                    file_name=file_info.file_name,
                    total_bytes=file_info.size_bytes,
                )
                timeout = aiohttp.ClientTimeout(total=self._timeout, sock_read=60)
                headers = {"apikey": self._api_key}
                # Inicializar ambos hashes para cálculo dual
                md5_hash = hashlib.md5(usedforsecurity=False)  # nosec B324 - used for file integrity checksum, not security
                sha256_hash = hashlib.sha256()

                # F5b: la descarga del CDN también va por el gateway. authorize()
                # ocurre dentro de request() (hop 0); un redirect a un host no
                # permitido se corta y la apikey no viaja a otro host.
                #
                # El CDN sirve el file_name crudo en la URL (espacios, paréntesis)
                # — p.ej. "All in one (all game versions)-32444-....zip". El
                # gateway rechaza whitespace a propósito (defensa contra header
                # injection), así que el cliente percent-encodes ANTES de mandarla.
                # Se encodea SOLO el path (urlsplit/urlunsplit): la query queda
                # intacta (firma/expiración del CDN) y caracteres como "%", "?",
                # "#" o "&" dentro del filename no pueden romper ni la URL ni el
                # query — un safe-set parcial dejaría esos huecos abiertos.
                try:
                    partes = urlsplit(file_info.download_url)
                except ValueError:
                    # Autoridad malformada (p.ej. corchetes sin cerrar): DownloadError
                    # sin la URL en el mensaje (la apikey no viaja aquí, pero la regla
                    # de la capa es no incluir URLs crudas en errores).
                    raise MalformedDownloadUrlError(
                        f"URL de descarga inválida para {file_info.file_name!r} (autoridad malformada)"
                    ) from None
                cdn_url = urlunsplit(
                    (
                        partes.scheme,
                        partes.netloc,
                        _quote_path_preservando_escapes(partes.path),
                        partes.query,
                        partes.fragment,
                    )
                )
                resp = await self._gateway.request("GET", cdn_url, session, headers=headers, timeout=timeout)
                try:
                    async with resp:
                        resp.raise_for_status()

                        if progress.total_bytes == 0:
                            content_length = resp.headers.get("Content-Length")
                            if content_length:
                                progress.total_bytes = int(content_length)

                        async with aiofiles.open(parcial, "wb") as fh:
                            async for chunk in resp.content.iter_chunked(self._chunk_size):
                                # Techo de bytes DURANTE el streaming — hermano de
                                # `ToolsInstaller._download_asset`. Un cuerpo más largo
                                # que el size declarado por la API (metadata stale, CDN
                                # mal configurado) se escribía entero: la validación de
                                # hash recién corre al final, así que primero se llenaba
                                # el disco. Peor, el OSError de disco lleno SÍ es
                                # reintentable y la pasada se repetía 5 veces. Se aborta
                                # apenas se excede, sin escribir el chunk que excede, y
                                # con un `DownloadSizeLimitError` que
                                # `_should_retry_nexus` no reintenta — clasificado por
                                # TIPO, no por texto del mensaje: el mensaje inserta el
                                # file_name externo y un nombre con 429/502/503/timeout
                                # habría parecido transitorio (review del PR #445). Con
                                # size publicado rige el declarado; con
                                # `size_bytes == 0` ("no declarado") rige el techo
                                # absoluto de respaldo (`_NEXUS_FALLBACK_MAX_BYTES`), la
                                # paridad real con el hermano GitHub y su
                                # `_GITHUB_ASSET_MAX_BYTES` (antes no había ninguno:
                                # metadata rota = streaming sin límite). No se usa
                                # Content-Length, que lo elige el mismo servidor cuyo
                                # cuerpo se acota.
                                progress.downloaded_bytes += len(chunk)
                                techo = file_info.size_bytes if file_info.size_bytes > 0 else _NEXUS_FALLBACK_MAX_BYTES
                                if progress.downloaded_bytes > techo:
                                    if file_info.size_bytes > 0:
                                        raise DownloadSizeLimitError(
                                            f"El cuerpo de {file_info.file_name!r} excede el tamaño declarado "
                                            f"({file_info.size_bytes} bytes) — descarga abortada."
                                        )
                                    raise DownloadSizeLimitError(
                                        f"El cuerpo de {file_info.file_name!r} excede el techo absoluto de respaldo "
                                        f"({_NEXUS_FALLBACK_MAX_BYTES // (1024 * 1024 * 1024)} GiB): la API de Nexus "
                                        "no publicó size — descarga abortada."
                                    )
                                await fh.write(chunk)
                                # Actualizar ambos hashes por chunk
                                md5_hash.update(chunk)
                                sha256_hash.update(chunk)
                                if progress_cb is not None:
                                    await progress_cb(progress)
                                # Yield the event loop para evitar bloquear el thread principal
                                await asyncio.sleep(0)

                except DownloadError:
                    # Techo de bytes excedido: el parcial no sirve para nada y el
                    # error ya es descriptivo — limpiar y propagar sin re-envolver
                    # (re-envolver lo haría indistinguible de un fallo de red).
                    await _cleanup(parcial)
                    raise
                except aiohttp.ClientError as exc:
                    await _cleanup(parcial)
                    raise DownloadError(f"Download failed for {file_info.file_name!r}: {exc}") from exc
                except (TimeoutError, OSError) as exc:
                    await _cleanup(parcial)
                    raise DownloadError(f"I/O or timeout error for {file_info.file_name!r}: {exc}") from exc

                # POST-DOWNLOAD: Validación de Hash estricta (MD5 contra Nexus API).
                # Si esto falla, lanza HashValidationError, lo atrapa Tenacity, limpia el archivo corrupto y reintenta.
                if file_info.md5:
                    actual_md5 = md5_hash.hexdigest()
                    if actual_md5.lower() != file_info.md5.lower():
                        await _cleanup(parcial)
                        raise HashValidationError(
                            f"MD5 mismatch for {file_info.file_name!r}: expected={file_info.md5!r} got={actual_md5!r}"
                        )
                    logger.info("MD5 validado OK para %s (%s)", file_info.file_name, actual_md5)
                else:
                    logger.warning(
                        "Sin hash MD5 provisto por Nexus para %s. Omitiendo validación MD5.",
                        file_info.file_name,
                    )

                # Calcular y registrar SHA256 para integridad local
                actual_sha256 = sha256_hash.hexdigest()
                logger.info("SHA256 calculado para %s: %s", file_info.file_name, actual_sha256)

                # Validar SHA256 si fue proporcionado
                if file_info.sha256:
                    if not validate_sha256_format(file_info.sha256):
                        logger.warning(
                            "Formato SHA256 inválido proporcionado para %s (se esperaban 64 chars hex)",
                            file_info.file_name,
                        )
                    elif actual_sha256.lower() != file_info.sha256.lower():
                        await _cleanup(parcial)
                        raise HashValidationError(
                            f"SHA256 mismatch for {file_info.file_name!r}: "
                            f"expected={file_info.sha256!r} got={actual_sha256!r}"
                        )
                    else:
                        logger.info("SHA256 validado OK para %s", file_info.file_name)

                try:
                    os.replace(parcial, dest)
                except OSError as exc:
                    await _cleanup(parcial)
                    raise DownloadError(
                        f"No se pudo publicar {file_info.file_name!r} en la carpeta de descargas: {exc}"
                    ) from exc
                dest_result = dest
        return dest_result

    async def _validate_manual_hash(self, file_info: FileInfo, path: pathlib.Path) -> None:
        """H-7: valida MD5 (y SHA256 si se proveyó) de un archivo obtenido por
        fallback manual, con la misma política estricta que la ruta premium.

        La ruta premium valida hash chunk-a-chunk durante la descarga; el
        fallback manual copiaba el archivo y retornaba sin validar nada más allá
        del tamaño, dejando pasar archivos corruptos o manipulados. En mismatch
        limpia el archivo y lanza HashValidationError.
        """
        # Determinar qué hashes son UTILIZABLES antes de leer el archivo.
        # Review copilot #257: si file_info.sha256 venía con formato inválido y no
        # había md5, el guard anterior (not md5 and not sha256) pasaba (sha256
        # truthy) y ambos bloques de comparación se salteaban → el archivo se
        # aceptaba SIN validar y SIN avisar. Ahora se avisa explícitamente y sólo
        # se computa el hash que efectivamente se va a comparar (eficiencia).
        has_md5 = bool(file_info.md5)
        sha256_usable = bool(file_info.sha256) and validate_sha256_format(file_info.sha256)
        if file_info.sha256 and not sha256_usable:
            logger.warning(
                "SHA256 de Nexus con formato inválido para %s; se ignora ese hash.",
                file_info.file_name,
            )
        if not has_md5 and not sha256_usable:
            logger.warning(
                "Sin hashes utilizables provistos por Nexus para %s; no se puede validar el fallback manual.",
                file_info.file_name,
            )
            return

        md5_hash = hashlib.md5(usedforsecurity=False) if has_md5 else None  # nosec B324 - integridad
        sha256_hash = hashlib.sha256() if sha256_usable else None

        def _read_and_hash() -> None:
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(self._chunk_size), b""):
                    if md5_hash is not None:
                        md5_hash.update(chunk)
                    if sha256_hash is not None:
                        sha256_hash.update(chunk)

        await asyncio.to_thread(_read_and_hash)

        if md5_hash is not None:
            actual_md5 = md5_hash.hexdigest()
            if actual_md5.lower() != file_info.md5.lower():
                await _cleanup(path)
                raise HashValidationError(
                    f"MD5 mismatch (fallback manual) for {file_info.file_name!r}: "
                    f"expected={file_info.md5!r} got={actual_md5!r}"
                )
            logger.info("MD5 validado OK (fallback manual) para %s (%s)", file_info.file_name, actual_md5)

        if sha256_hash is not None:
            actual_sha256 = sha256_hash.hexdigest()
            if actual_sha256.lower() != file_info.sha256.lower():
                await _cleanup(path)
                raise HashValidationError(
                    f"SHA256 mismatch (fallback manual) for {file_info.file_name!r}: "
                    f"expected={file_info.sha256!r} got={actual_sha256!r}"
                )
            logger.info("SHA256 validado OK (fallback manual) para %s", file_info.file_name)

    async def _handle_manual_fallback(
        self,
        file_info: FileInfo,
        dest: pathlib.Path,
        progress_cb: ProgressCallback,
    ) -> pathlib.Path:
        """Fallback for non-premium accounts: open browser and watch staging_dir."""
        import shutil
        import webbrowser

        # Generate official download tab URL
        url = (
            f"https://www.nexusmods.com/{self._game_domain}"
            f"/mods/{file_info.nexus_id}?tab=files&file_id={file_info.file_id}"
        )

        logger.info("Premium required. Opening browser for manual download: %s", url)
        try:
            webbrowser.open(url)
        except Exception as exc:
            logger.warning("Could not open browser: %s. Please visit %s manually.", exc, url)

        # Assuming the user drops it directly into MO2 downloads folder if they use MO2,
        # but here we'll watch the mo2 `downloads` folder as well.
        # Staging dir is `mods`, its parent is the mo2 root.
        mo2_downloads_dir = self._staging_dir.parent / "downloads"
        mo2_downloads_dir.mkdir(parents=True, exist_ok=True)

        logger.info("Waiting for %r to appear in %s ...", file_info.file_name, mo2_downloads_dir)

        # Poll the downloads folder
        target_in_downloads = safe_join(mo2_downloads_dir, file_info.file_name)

        timeout_seconds = 3600  # Wait up to 1 hour
        poll_interval = 2.0
        elapsed = 0.0

        while elapsed < timeout_seconds:
            # Allow user to just put it directly in staging dir
            if dest.exists():
                dest_size = dest.stat().st_size
                if dest_size > 0:
                    if file_info.size_bytes > 0 and dest_size != file_info.size_bytes:
                        pass  # Still downloading
                    else:
                        try:
                            # On Windows, browsers lock the file for writing while downloading.
                            # If we can open it in append mode, the browser has released the lock.
                            with open(dest, "a"):
                                pass
                            logger.info(
                                "Manual download detected directly in staging dir: %s",
                                dest,
                            )
                            await self._validate_manual_hash(file_info, dest)
                            return dest
                        except (PermissionError, OSError):
                            pass  # Locked/Downloading

            # Poll the MO2 downloads directory
            if target_in_downloads.exists():
                target_size = target_in_downloads.stat().st_size
                if target_size > 0:
                    # Heuristic 1: If size known, it must match.
                    is_size_met = (file_info.size_bytes == 0) or (target_size == file_info.size_bytes)

                    if is_size_met:
                        try:
                            # Heuristic 2: Verify the OS-level file lock is released.
                            with open(target_in_downloads, "a"):
                                pass

                            # Extra validation for unknown size: wait 1s to ensure size stability
                            if file_info.size_bytes == 0:
                                await asyncio.sleep(1)
                                target_size_new = target_in_downloads.stat().st_size
                                if target_size_new != target_size:
                                    raise PermissionError("File size changed, still downloading")

                            # Hermano del camino premium: el staging puede ser la carpeta que MO2 vigila, así que
                            # la copia se valida como .part y recién entonces toma su nombre (_SUFIJO_PARCIAL).
                            parcial = _ruta_parcial(self._staging_dir, file_info.file_name)
                            await asyncio.to_thread(shutil.copy2, target_in_downloads, parcial)
                            await self._validate_manual_hash(file_info, parcial)
                            await asyncio.to_thread(os.replace, parcial, dest)
                            logger.info("Manual download detected and copied: %s", dest)
                            return dest
                        except (PermissionError, OSError):
                            pass

            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

        raise DownloadError(f"Manual download for {file_info.file_name} timed out after 1 hour.")

    async def _get_download_url(
        self,
        nexus_id: int,
        file_id: int,
        session: aiohttp.ClientSession,
    ) -> str:
        """Fetch the CDN download URL from the Nexus premium download-link endpoint.

        Args:
            nexus_id: Nexus Mods numeric mod ID.
            file_id: Nexus Mods numeric file ID.
            session: Active :class:`aiohttp.ClientSession`.

        Returns:
            CDN URI string.

        Raises:
            DownloadError: When the API returns an error or no links.
        """
        url = f"{_NEXUS_API_BASE}/games/{self._game_domain}/mods/{nexus_id}/files/{file_id}/download_link.json"

        headers = {"apikey": self._api_key, "Accept": "application/json"}
        meta_timeout = aiohttp.ClientTimeout(total=30)

        # F5b: egress por el gateway (re-auth de redirect + saneo de apikey).
        resp = await self._gateway.request("GET", url, session, headers=headers, timeout=meta_timeout)
        try:
            if resp.status in (401, 403):
                raise PremiumRequiredError("Premium API key required to generate download links")
            if resp.status == 404:
                raise DownloadError(f"Download link not found for file {file_id} of mod {nexus_id}")
            resp.raise_for_status()
            links = await resp.json()
        finally:
            resp.release()

        if not links:
            raise DownloadError(f"No CDN download links available for file {file_id}")

        # Prefer the first link (Nexus orders by preference).
        uri: str = links[0]["URI"]
        return uri


def _ruta_parcial(staging_dir: pathlib.Path, file_name: str) -> pathlib.Path:
    """``<staging>/<nombre>.part`` validado con ``safe_join``, igual que el destino.

    Un ``.part`` que ya fuera un enlace hacia fuera del staging desviaría la escritura
    (y la copia del fallback manual) fuera del sandbox: ``safe_join`` resuelve y lo rechaza
    con ``PathViolationError``.
    """
    return safe_join(staging_dir, file_name + _SUFIJO_PARCIAL)


async def _cleanup(path: pathlib.Path) -> None:
    """Silently remove *path* if it exists (partial-download cleanup)."""
    try:
        if path.exists():
            path.unlink()
    except OSError:
        logger.warning("Could not remove partial download at %s", path)
