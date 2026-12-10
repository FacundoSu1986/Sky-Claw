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


class ArchivoNoCorrespondeError(HashValidationError):
    """``md5_search`` de Nexus dice que el archivo bajado no es el mod/archivo pedido.

    No se reintenta (:func:`_should_retry_nexus`): bajar otra vez el mismo archivo da el mismo MD5.
    """


#: Cómo quedó validado un archivo entregado. Es lo que el operador ve en Descargas (rig MVP 2026-12-07, P9).
VALIDADO_MD5_NEXUS = "md5_nexus"
VALIDADO_SHA256 = "sha256"
VALIDADO_MD5_SEARCH = "md5_search"
SIN_VALIDAR = "sin_validar"

#: Copia numerada que deja el navegador cuando el nombre ya existe: ``Mod (1).zip`` (Chrome/Edge) o ``Mod(1).zip``
#: (Firefox). El grupo ``base`` es el nombre sin el número (rig MVP 2026-12-07, P9).
_COPIA_NUMERADA = re.compile(r"^(?P<base>.+?) ?\((?P<n>\d{1,3})\)$")


@dataclass(frozen=True, slots=True)
class DescargaEntregada:
    """El archivo que quedó en la carpeta de descargas y cómo se validó."""

    ruta: pathlib.Path
    validacion: str

    @property
    def validada(self) -> bool:
        return self.validacion != SIN_VALIDAR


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
    if isinstance(exc, (DownloadSizeLimitError, MalformedDownloadUrlError, ArchivoNoCorrespondeError)):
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

    def pagina_de_archivo(self, file_info: FileInfo) -> str:
        """Página pública de Nexus donde el operador baja el archivo a mano (cuenta gratuita)."""
        return (
            f"https://www.nexusmods.com/{self._game_domain}"
            f"/mods/{file_info.nexus_id}?tab=files&file_id={file_info.file_id}"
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
        """La ruta del archivo entregado. Para saber además cómo se validó, :meth:`descargar`."""
        return (await self.descargar(file_info, session, progress_cb)).ruta

    async def descargar(
        self,
        file_info: FileInfo,
        session: aiohttp.ClientSession,
        progress_cb: ProgressCallback = None,
    ) -> DescargaEntregada:
        """Baja (o espera la descarga manual de) *file_info* y devuelve la ruta real y cómo quedó validada."""
        # Security: validate the filename before touching the filesystem.
        # Callers may construct FileInfo directly (bypassing get_file_info),
        # so this is the authoritative enforcement point.
        assert_safe_component(file_info.file_name, field="file_name")

        # Handle FREE_FALLBACK before the retry loop – no retry needed here
        async with self._semaphore:
            self._staging_dir.mkdir(parents=True, exist_ok=True)
            dest = safe_join(self._staging_dir, file_info.file_name)
            if file_info.download_url == "FREE_FALLBACK":
                return await self._handle_manual_fallback(file_info, dest, progress_cb, session=session)

        dest_result: DescargaEntregada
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
                    validacion = VALIDADO_MD5_NEXUS
                else:
                    # `files/{id}.json` de Nexus no trae md5: se valida abajo con md5_search si no hay sha256.
                    validacion = SIN_VALIDAR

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
                        if validacion == SIN_VALIDAR:
                            validacion = VALIDADO_SHA256

                if validacion == SIN_VALIDAR:
                    # Hermano del fallback manual: la misma primitiva decide si el archivo es el pedido.
                    validacion = await self._validar_por_md5_search(file_info, md5_hash.hexdigest(), parcial, session)

                try:
                    os.replace(parcial, dest)
                except OSError as exc:
                    await _cleanup(parcial)
                    raise DownloadError(
                        f"No se pudo publicar {file_info.file_name!r} en la carpeta de descargas: {exc}"
                    ) from exc
                dest_result = DescargaEntregada(dest, validacion)
        return dest_result

    async def _md5_coincide_en_nexus(
        self,
        file_info: FileInfo,
        md5_hex: str,
        session: aiohttp.ClientSession | None,
    ) -> bool | None:
        """Consulta ``md5_search`` de Nexus (anda con cuenta gratuita).

        ``True``: Nexus conoce ese MD5 como el archivo *file_id* del mod *nexus_id*. ``False``: no lo conoce
        (404) o lo conoce como otro archivo. ``None``: no se pudo preguntar (sin sesión, red, 429/5xx, respuesta
        rara); el que llama decide qué hacer con la duda.
        """
        if session is None:
            return None
        url = f"{_NEXUS_API_BASE}/games/{self._game_domain}/mods/md5_search/{md5_hex}.json"
        headers = {"apikey": self._api_key, "Accept": "application/json"}
        try:
            # F5b: egress por el gateway, como el resto de las llamadas a la API.
            resp = await self._gateway.request(
                "GET", url, session, headers=headers, timeout=aiohttp.ClientTimeout(total=30)
            )
            try:
                if resp.status == 404:
                    return False
                if resp.status != 200:
                    logger.warning("md5_search respondió %s para %s.", resp.status, file_info.file_name)
                    return None
                datos = await resp.json()
            finally:
                resp.release()
        except Exception as exc:
            logger.warning("No se pudo consultar md5_search para %s: %s", file_info.file_name, exc)
            return None
        if not isinstance(datos, list):
            return None
        for entrada in datos:
            if not isinstance(entrada, dict):
                continue
            mod = entrada.get("mod")
            archivo = entrada.get("file_details")
            if (
                isinstance(mod, dict)
                and isinstance(archivo, dict)
                and mod.get("mod_id") == file_info.nexus_id
                and archivo.get("file_id") == file_info.file_id
            ):
                return True
        return False

    async def _validar_por_md5_search(
        self,
        file_info: FileInfo,
        md5_hex: str,
        ruta: pathlib.Path,
        session: aiohttp.ClientSession | None,
    ) -> str:
        """Valida *ruta* con ``md5_search``. Si Nexus dice que no es el archivo pedido, la borra y lanza.

        Si Nexus no responde, el archivo se acepta como ``SIN_VALIDAR`` (lo ve el operador en Descargas).
        """
        coincide = await self._md5_coincide_en_nexus(file_info, md5_hex, session)
        if coincide is True:
            logger.info("MD5 validado con md5_search de Nexus para %s (%s)", file_info.file_name, md5_hex)
            return VALIDADO_MD5_SEARCH
        if coincide is False:
            await _cleanup(ruta)
            raise ArchivoNoCorrespondeError(
                f"El archivo {file_info.file_name!r} (MD5 {md5_hex}) no es el archivo {file_info.file_id} del mod "
                f"{file_info.nexus_id} según Nexus (md5_search). Se descartó: bajá de nuevo el archivo correcto."
            )
        logger.warning(
            "Nexus no confirmó %s con md5_search: no se puede validar y queda SIN VALIDAR.",
            file_info.file_name,
        )
        return SIN_VALIDAR

    async def _validate_manual_hash(
        self,
        file_info: FileInfo,
        path: pathlib.Path,
        session: aiohttp.ClientSession | None = None,
    ) -> str:
        """H-7: valida un archivo obtenido por fallback manual con la misma política que la ruta premium.

        Con MD5 o SHA256 de Nexus se comparan contra el archivo (mismatch: se limpia y lanza
        ``HashValidationError``). Sin hashes utilizables, que es lo normal porque ``files/{id}.json`` no trae md5,
        se consulta ``md5_search`` (rig MVP 2026-12-07, P9). Devuelve cómo quedó validado.
        """
        # Review copilot #257: un sha256 con formato inválido no cuenta como hash utilizable.
        has_md5 = bool(file_info.md5)
        sha256_usable = bool(file_info.sha256) and validate_sha256_format(file_info.sha256)
        if file_info.sha256 and not sha256_usable:
            logger.warning(
                "SHA256 de Nexus con formato inválido para %s; se ignora ese hash.",
                file_info.file_name,
            )
        if not has_md5 and not sha256_usable:
            logger.info("Sin hashes provistos por Nexus para %s; se consulta md5_search.", file_info.file_name)

        md5_hash = hashlib.md5(usedforsecurity=False)  # nosec B324 - integridad, no seguridad
        sha256_hash = hashlib.sha256() if sha256_usable else None

        def _read_and_hash() -> None:
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(self._chunk_size), b""):
                    md5_hash.update(chunk)
                    if sha256_hash is not None:
                        sha256_hash.update(chunk)

        await asyncio.to_thread(_read_and_hash)
        actual_md5 = md5_hash.hexdigest()

        if has_md5:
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

        if has_md5:
            return VALIDADO_MD5_NEXUS
        if sha256_hash is not None:
            return VALIDADO_SHA256
        return await self._validar_por_md5_search(file_info, actual_md5, path, session)

    def _carpetas_del_fallback(self) -> list[pathlib.Path]:
        """Dónde se espera el archivo bajado a mano: la carpeta de descargas y, por compatibilidad,
        ``<padre>/downloads`` (el layout viejo con el staging en ``mods``). La segunda no se crea."""
        carpetas = [self._staging_dir]
        legacy = self._staging_dir.parent / "downloads"
        if os.path.normcase(os.path.abspath(legacy)) != os.path.normcase(os.path.abspath(self._staging_dir)):
            carpetas.append(legacy)
        return carpetas

    def _archivo_listo(self, ruta: pathlib.Path, file_info: FileInfo) -> bool:
        """El navegador terminó con *ruta*: tamaño esperado (si se conoce) y sin el lock de escritura."""
        try:
            tamano = ruta.stat().st_size
            if tamano <= 0 or (file_info.size_bytes > 0 and tamano != file_info.size_bytes):
                return False
            # En Windows el navegador tiene el archivo bloqueado mientras baja; abrirlo para agregar lo confirma.
            with open(ruta, "a"):
                pass
        except OSError:
            return False
        return True

    async def _estable(self, ruta: pathlib.Path, file_info: FileInfo) -> bool:
        """Sin tamaño publicado, se exige que el tamaño no cambie durante un segundo."""
        if file_info.size_bytes > 0:
            return True
        try:
            antes = ruta.stat().st_size
            await asyncio.sleep(1)
            return ruta.stat().st_size == antes
        except OSError:
            return False

    async def _handle_manual_fallback(
        self,
        file_info: FileInfo,
        dest: pathlib.Path,
        progress_cb: ProgressCallback,
        *,
        session: aiohttp.ClientSession | None = None,
    ) -> DescargaEntregada:
        """Fallback para cuentas sin premium: abre la página del archivo y espera que el operador lo baje.

        Acepta el nombre exacto o la copia numerada del navegador (``Mod (1).zip``), que toma el nombre canónico. Si
        hay más de una candidata no elige: falla y pide dejar una sola (rig MVP 2026-12-07, P9).
        """
        import shutil
        import webbrowser

        url = self.pagina_de_archivo(file_info)

        logger.info("Premium required. Opening browser for manual download: %s", url)
        try:
            webbrowser.open(url)
        except Exception as exc:
            logger.warning("Could not open browser: %s. Please visit %s manually.", exc, url)

        carpetas = self._carpetas_del_fallback()
        logger.info(
            "Esperando %r (o su copia numerada, p. ej. «(1)») en %s ...",
            file_info.file_name,
            ", ".join(str(c) for c in carpetas),
        )

        timeout_seconds = 3600  # Wait up to 1 hour
        poll_interval = 2.0
        elapsed = 0.0

        while elapsed < timeout_seconds:
            # Review #1136: el nombre exacto y las copias se cuentan JUNTOS antes de elegir. Si el exacto es un archivo
            # viejo y el navegador guardó el nuevo como «(1)», preferir el exacto entregaría el viejo.
            exacto_listo = self._archivo_listo(dest, file_info)
            listas = [
                candidata
                for carpeta in carpetas
                for candidata in _candidatas_del_navegador(carpeta, file_info.file_name)
                if candidata != dest and self._archivo_listo(candidata, file_info)
            ]
            if len(listas) + (1 if exacto_listo else 0) > 1:
                todas = ([dest] if exacto_listo else []) + listas
                raise DownloadError(
                    f"Hay más de un archivo que puede ser {file_info.file_name!r}: "
                    f"{', '.join(str(c) for c in todas)}. Dejá uno solo y volvé a pedir la descarga."
                )
            if exacto_listo and await self._estable(dest, file_info):
                try:
                    validacion = await self._validate_manual_hash(file_info, dest, session)
                    logger.info("Descarga manual detectada en la carpeta de descargas: %s", dest)
                    return DescargaEntregada(dest, validacion)
                except PermissionError:
                    pass

            if listas and await self._estable(listas[0], file_info):
                candidata = listas[0]
                try:
                    if candidata.parent == dest.parent:
                        # Copia numerada en la misma carpeta: se valida donde está y toma el nombre canónico.
                        validacion = await self._validate_manual_hash(file_info, candidata, session)
                        await asyncio.to_thread(os.replace, candidata, dest)
                    else:
                        # Hermano del camino premium: el staging puede ser la carpeta que MO2 vigila, así que
                        # la copia se valida como .part y recién entonces toma su nombre (_SUFIJO_PARCIAL).
                        parcial = _ruta_parcial(self._staging_dir, file_info.file_name)
                        await asyncio.to_thread(shutil.copy2, candidata, parcial)
                        try:
                            validacion = await self._validate_manual_hash(file_info, parcial, session)
                        except HashValidationError:
                            # Review #1136: la validación borró el .part; el original rechazado también se va, como
                            # en las otras ramas. Si no, cada reintento lo volvía a encontrar y fallaba igual.
                            await _cleanup(candidata)
                            raise
                        await asyncio.to_thread(os.replace, parcial, dest)
                    logger.info("Descarga manual detectada (%s) y publicada como %s", candidata, dest)
                    return DescargaEntregada(dest, validacion)
                except PermissionError:
                    pass

            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

        raise DownloadError(
            f"No apareció {file_info.file_name} en {', '.join(str(c) for c in carpetas)} después de 1 hora."
        )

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


def _candidatas_del_navegador(carpeta: pathlib.Path, file_name: str) -> list[pathlib.Path]:
    """El archivo con su nombre exacto o una copia numerada del navegador (``Mod (1).zip``), dentro de *carpeta*.

    Cada candidata pasa por ``safe_join``: un enlace que sale de la carpeta no se toma.
    """
    canonico = pathlib.Path(file_name)
    try:
        nombres = sorted(hijo.name for hijo in carpeta.iterdir())
    except OSError:
        return []
    candidatas: list[pathlib.Path] = []
    for nombre in nombres:
        if nombre != file_name:
            ruta = pathlib.Path(nombre)
            numerada = _COPIA_NUMERADA.match(ruta.stem)
            if ruta.suffix != canonico.suffix or numerada is None or numerada.group("base") != canonico.stem:
                continue
        try:
            candidatas.append(safe_join(carpeta, nombre))
        except PathViolationError:
            logger.warning("Se ignora %s: sale de la carpeta de descargas.", carpeta / nombre)
    return candidatas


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
