"""Network Gateway Proxy – egress control for all HTTP traffic.

Every outbound request made by Sky-Claw **must** pass through
:class:`NetworkGateway`.  The gateway enforces:

* **Domain allow-list** – only ``*.nexusmods.com`` and
  ``api.telegram.org/bot*`` traffic is permitted.
* **Method restrictions** – e.g. only ``GET`` towards Nexus Mods.
* **Private-IP blocking** – prevents SSRF to ``127.0.0.0/8``,
  ``10.0.0.0/8``, ``192.168.0.0/16``, link-local, etc.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import math
import re
import socket
import ssl
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import ParseResult, urlparse

import aiohttp
from aiohttp.abc import ResolveResult

from sky_claw.config import (
    ALLOWED_HOSTS,
    ALLOWED_METHODS,
    TELEGRAM_PATH_PREFIX,
)

logger = logging.getLogger("SkyClaw.Security")

_TOKEN_DE_BOT_RE = re.compile(r"bot[0-9]+(?::|%3[aA])[^/?#\s]+")
_CREDENCIAL_DE_AUTORIDAD_RE = re.compile(r"//[^/?#]*@")
_QUERY_O_FRAGMENTO_RE = re.compile(r"[?#].*", re.DOTALL)


def url_sin_secretos(url: str) -> str:
    """*url* apta para un mensaje: sin token de bot, usuario/clave ni query (los CDN firman ahí la descarga).

    Trabaja con el texto y no con ``urlparse``: también recibe las URLs que se rechazan por malformadas.
    """
    limpia = _QUERY_O_FRAGMENTO_RE.sub("?[REDACTED]", url)
    limpia = _CREDENCIAL_DE_AUTORIDAD_RE.sub("//[REDACTED]@", limpia)
    return _TOKEN_DE_BOT_RE.sub("bot[REDACTED]", limpia)


class EgressViolationError(Exception):
    """Raised when a request violates egress policy."""


class NetworkGatewayTimeoutError(Exception):
    """Raised when an egress request exceeds the safe timeout bounds."""


#: Timeout por hop aplicado cuando el caller NO fija uno. Acota el cuelgue de
#: cualquier egress — incluido un upload multipart — de forma finita y predecible.
DEFAULT_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=45, connect=10)

#: Techo absoluto de duración para CUALQUIER hop. El caller puede pedir un deadline
#: MÁS CORTO, nunca uno mayor ni infinito: el gateway selecciona el máximo. Se fija
#: por encima del deadline legítimo más largo del repo (descarga de Nexus, 600 s)
#: para no acotar por debajo a un caller real.
MAX_REQUEST_TIMEOUT_SECONDS = 600.0


def _acotar_timeout(timeout: Any) -> aiohttp.ClientTimeout:
    """Devuelve un ``ClientTimeout`` finito y acotado al techo del gateway.

    Cierra el bypass de la política: un caller NO puede convertir el límite seguro
    en una espera infinita.

    - ``None`` (kwarg ausente o ``timeout=None`` explícito) ⇒ el default seguro;
      ``None`` NUNCA significa "sin deadline".
    - Un valor que no sea ``aiohttp.ClientTimeout`` ⇒ rechazado.
    - Campos no finitos (``inf``/``nan``), nulos o no positivos ⇒ rechazados.
    - Un valor por encima de :data:`MAX_REQUEST_TIMEOUT_SECONDS` ⇒ acotado.
    """
    if timeout is None:
        return DEFAULT_REQUEST_TIMEOUT
    if not isinstance(timeout, aiohttp.ClientTimeout):
        raise EgressViolationError(f"timeout must be an aiohttp.ClientTimeout, got {type(timeout).__name__}")

    def _campo(valor: float | None, nombre: str) -> float | None:
        if valor is None:
            return None
        if not math.isfinite(valor) or valor <= 0:
            raise EgressViolationError(f"timeout.{nombre}={valor!r} must be a finite positive number")
        return min(valor, MAX_REQUEST_TIMEOUT_SECONDS)

    total = _campo(timeout.total, "total")
    if total is None:
        raise EgressViolationError("timeout.total must be finite: an unbounded deadline is not allowed")
    return aiohttp.ClientTimeout(
        total=total,
        connect=_campo(timeout.connect, "connect"),
        sock_read=_campo(timeout.sock_read, "sock_read"),
        sock_connect=_campo(timeout.sock_connect, "sock_connect"),
    )


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """Immutable snapshot of the egress rules the gateway evaluates."""

    allowed_hosts: frozenset[str] = field(default_factory=lambda: ALLOWED_HOSTS)
    allowed_methods: dict[str, frozenset[str]] = field(default_factory=lambda: dict(ALLOWED_METHODS))
    telegram_path_prefix: str = TELEGRAM_PATH_PREFIX
    block_private_ips: bool = True


class GatewayTCPConnector(aiohttp.TCPConnector):
    """Custom TCPConnector that enforces strict SSL and uses a safe resolver to prevent SSRF."""

    def __init__(self, gateway: NetworkGateway, **kwargs: Any) -> None:
        # Comparte el pin cache DNS del gateway → todos los connectors del mismo
        # gateway pinean juntos (cierra el rebinding app-wide, no per-connector).
        resolver = SafeResolver(gateway._policy, gateway._dns_pins)
        if "ssl" not in kwargs:
            kwargs["ssl"] = ssl.create_default_context()
        super().__init__(resolver=resolver, **kwargs)


_MAX_PINNED_ENTRIES = 1024


def _is_blocked_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Devuelve ``True`` si *addr* debe bloquearse por seguridad SSRF.

    Normaliza direcciones IPv6 que envuelven una IPv4 (``::ffff:127.0.0.1``)
    antes de clasificar: ``IPv6Address.is_loopback`` devuelve ``False`` para la
    forma mapeada aunque la IPv4 subyacente sea loopback — un bypass clásico de
    SSRF en Python < 3.13. Cubre además ``is_multicast``, ``is_reserved`` y
    ``is_unspecified`` (``0.0.0.0`` / ``::``), que enrutan a interfaces locales y
    que el filtro anterior (solo ``is_private``/``is_loopback``/``is_link_local``)
    dejaba pasar.
    """
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


# Cabeceras que portan credenciales del host original y que NO deben viajar a
# otro host tras un redirect. aiohttp elimina ``Authorization`` en redirects
# cross-host, pero no toca las custom (``apikey``); como request() re-emite los
# kwargs a mano con allow_redirects=False, el saneo lo hace el gateway.
_SENSITIVE_REDIRECT_HEADERS = frozenset(
    {"authorization", "proxy-authorization", "cookie", "apikey", "x-api-key", "x-subscription-token"}
)


def _strip_sensitive_headers(headers: Any) -> Any:
    """Devuelve una copia de *headers* sin las cabeceras sensibles (case-insensitive).

    Copia siempre (no muta el dict del caller). Preserva el resto de cabeceras.
    """
    if not headers:
        return headers
    return {k: v for k, v in headers.items() if k.lower() not in _SENSITIVE_REDIRECT_HEADERS}


class SafeResolver(aiohttp.abc.AbstractResolver):
    """DNS resolver with IP validation and pinning against TOCTOU/rebinding.

    Once a hostname is resolved and validated, the result is *pinned* for the
    lifetime of this resolver instance.  Subsequent ``resolve()`` calls for the
    same ``(host, port)`` return the cached answer, preventing an attacker from
    swapping DNS records between the check and the use (DNS rebinding).

    The pin cache is an LRU OrderedDict capped at ``_MAX_PINNED_ENTRIES`` entries
    to prevent unbounded memory growth when many distinct hostnames are resolved.

    Cuando se inyecta ``dns_pins`` (la caché del :class:`NetworkGateway`), TODOS
    los resolvers de ese gateway comparten UNA caché: el primer host validado
    queda pineado para todas las conexiones del gateway, cerrando el gap de
    DNS-rebinding app-wide (sin ella, cada connector re-resolvía desde cero). Sin
    inyección (``dns_pins=None``), el resolver es standalone con su propia caché.
    """

    def __init__(
        self,
        policy: EgressPolicy,
        dns_pins: OrderedDict[tuple[str, int, int], list[ResolveResult]] | None = None,
    ) -> None:
        self._policy = policy
        # Caché compartida (del gateway) cuando se inyecta; propia si no. ``_owns_pins``
        # decide si ``close()`` puede limpiarla (nunca wipear la del gateway).
        self._owns_pins = dns_pins is None
        self._pinned: OrderedDict[tuple[str, int, int], list[ResolveResult]] = (
            dns_pins if dns_pins is not None else OrderedDict()
        )

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[ResolveResult]:
        # ``family`` es parte de la clave: con la caché compartida entre connectors,
        # un pin IPv4 no debe servirse a un connector que pidió AF_INET6 (rompería a
        # callers IPv6-only y enrutaría por una familia que el caller deshabilitó).
        pin_key = (host, port, family)

        # DNS Pinning: return the previously validated result if available.
        pinned = self._pinned.get(pin_key)
        if pinned is not None:
            # LRU: promote to most-recently-used end.
            self._pinned.move_to_end(pin_key)
            return pinned

        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(
                host,
                port,
                family=family,
                type=socket.SOCK_STREAM,
            )
        except (socket.gaierror, OSError) as e:
            raise OSError(f"DNS resolution failed for '{host}': {e}") from e

        if not infos:
            raise OSError(f"DNS resolution failed for '{host}'")

        result: list[ResolveResult] = []
        for info in infos:
            ip_str, puerto = info[4][0], info[4][1]
            if not isinstance(ip_str, str) or not isinstance(puerto, int):
                # Un Python sin IPv6 da (familia, bytes crudos): no hay una IP que validar.
                raise EgressViolationError(f"Resolved address for '{host}' is not an IP address — SSRF block")
            addr = ipaddress.ip_address(ip_str)  # ValueError → reject unparseable IPs
            if self._policy.block_private_ips and _is_blocked_ip(addr):
                raise EgressViolationError(
                    f"Resolved address {addr} for '{host}' is private/loopback or non-routable "
                    "(multicast/reserved/unspecified/IPv4-mapped) — SSRF block"
                )

            result.append(
                {
                    "hostname": host,
                    "host": ip_str,
                    "port": puerto,
                    "family": info[0],
                    "proto": info[2],
                    "flags": socket.AI_NUMERICHOST,
                }
            )

        if not result:
            raise OSError(f"No valid addresses resolved for '{host}'")

        # Pin the validated addresses — all future calls bypass DNS entirely.
        self._pinned[pin_key] = result
        # LRU eviction: drop oldest entry when cap is exceeded.
        if len(self._pinned) > _MAX_PINNED_ENTRIES:
            self._pinned.popitem(last=False)
        return result

    async def close(self) -> None:
        # Solo limpiar la caché propia; la caché compartida del gateway persiste
        # entre connectors (su lifecycle lo maneja el gateway, no un connector suelto).
        if self._owns_pins:
            self._pinned.clear()


class NetworkGateway:
    """Mandatory middleware for all outbound HTTP traffic.

    Usage::

        gw = NetworkGateway()
        gw.authorize("GET", "https://www.nexusmods.com/skyrimspecialedition/mods/1234")
    """

    def __init__(self, policy: EgressPolicy | None = None) -> None:
        self._policy = policy or EgressPolicy()
        # Pin cache DNS ÚNICO por gateway: todos los SafeResolver de sus connectors
        # lo comparten (vía GatewayTCPConnector) → el rebinding queda cerrado para
        # todo el egress que use este gateway, no solo dentro de un connector.
        self._dns_pins: OrderedDict[tuple[str, int, int], list[ResolveResult]] = OrderedDict()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    # Strict pre-validation: prevents scheme smuggling and CRLF injection.
    # Runs BEFORE urlparse, which is historically lenient with malformed inputs.
    # Allow `[` as the first authority character for IPv6 literals per RFC 3986.
    _STRICT_PREFIX_RE = re.compile(r"^https?://(?:[a-zA-Z0-9]|\[)")

    async def authorize(self, method: str, url: str) -> None:
        """Validate *method* + *url* against the egress policy.

        Raises :class:`EgressViolationError` when the request is not permitted.

        H-01 hardening (Fixed): Rejects embedded control characters (CRLF) and
        triple-slash scheme smuggling before ``urlparse`` sees them.
        """
        method = method.upper()

        stripped = url.strip()
        if stripped != url:
            raise EgressViolationError("URL rejected: Leading or trailing whitespace not allowed.")

        # Block any embedded control characters, spaces, or non-ASCII (CRLF smuggling vector).
        if any(ord(c) <= 32 or ord(c) >= 127 for c in stripped):
            raise EgressViolationError(
                f"URL rejected: Contains control characters or whitespace: {url_sin_secretos(url)!r}"
            )

        # Block triple slashes (e.g. https:///evil.com) and ensure it starts with an alphanumeric host.
        if not self._STRICT_PREFIX_RE.match(stripped):
            raise EgressViolationError(
                f"URL rejected: Must start with http(s):// followed by alphanumeric: {url_sin_secretos(url)!r}"
            )

        try:
            parsed = urlparse(stripped)
        except ValueError as exc:
            # urlparse raises ValueError for malformed IPv6 literals (e.g. http://[bad).
            # Re-raise as EgressViolationError so callers see a consistent gateway error.
            raise EgressViolationError(
                f"URL rejected: Malformed authority (invalid IPv6 literal?): {url_sin_secretos(url)!r}"
            ) from exc
        hostname = (parsed.hostname or "").lower()

        if not hostname:
            raise EgressViolationError(f"URL has no hostname: {url_sin_secretos(url)}")

        # Check raw literal IPs just in case
        try:
            addr = ipaddress.ip_address(hostname)
            if self._policy.block_private_ips and _is_blocked_ip(addr):
                raise EgressViolationError(
                    f"Literal address {addr} is a private/loopback or non-routable IP "
                    "(multicast/reserved/unspecified/IPv4-mapped)"
                )
        except ValueError:
            pass

        self._check_scheme_allowed(parsed)
        self._check_host_allowed(hostname)
        self._check_method_allowed(method, hostname)
        self._check_telegram_path(hostname, parsed.path)

    async def request(
        self,
        method: str,
        url: str,
        session: aiohttp.ClientSession,
        max_redirects: int = 5,
        allowed_redirect_hosts: frozenset[str] | None = None,
        **kwargs: Any,
    ) -> aiohttp.ClientResponse:
        """Authorize and execute an HTTP request with redirect validation.

        DNS Pinning is handled automatically by GatewayTCPConnector.
        Redirect validation (H4): ``allow_redirects=False`` is enforced. Each redirect
        Location is re-authorized through the full egress policy before being followed.

        Args:
            allowed_redirect_hosts: Optional frozenset of hostnames (e.g.
                GITHUB_RELEASE_ASSET_REDIRECT_HOSTS) that are permitted as
                redirect *targets* only.  These hosts bypass the ALLOWED_HOSTS
                check but still undergo scheme and private-IP validation.
                The *initial* URL is always fully authorized regardless.
        """
        kwargs["allow_redirects"] = False
        # La política de timeout la SELECCIONA el gateway: se valida/acota una sola
        # vez y el resultado viaja a cada hop. Un ``timeout`` inválido o infinito se
        # rechaza acá, antes de cualquier llamada de red.
        kwargs["timeout"] = _acotar_timeout(kwargs.get("timeout"))

        try:
            original_host = (urlparse(url).hostname or "").lower()
        except ValueError:
            # authorize() (hop 0) traduce la URL malformada a EgressViolationError; no
            # dejamos que el ValueError crudo de urlparse escape y rompa el contrato de error.
            original_host = ""
        current_url = url
        for hop in range(max_redirects + 1):
            # The initial URL always goes through full authorize().
            # Redirect hops to pre-approved CDN hosts skip the ALLOWED_HOSTS
            # check but still enforce scheme and private-IP policy.
            if hop > 0 and allowed_redirect_hosts is not None:
                parsed_redir = urlparse(current_url)
                redir_host = (parsed_redir.hostname or "").lower()
                if redir_host in allowed_redirect_hosts:
                    self._check_scheme_allowed(parsed_redir)
                    try:
                        addr = ipaddress.ip_address(redir_host)
                        if self._policy.block_private_ips and _is_blocked_ip(addr):
                            raise EgressViolationError(
                                f"Redirect target {addr} is a private/loopback or non-routable IP "
                                "(multicast/reserved/unspecified/IPv4-mapped)"
                            )
                    except ValueError:
                        pass
                    logger.debug("Redirect hop %d allowed via redirect-host list: %s", hop, redir_host)
                else:
                    await self.authorize(method, current_url)
            else:
                await self.authorize(method, current_url)

            parsed = urlparse(current_url)
            self._check_scheme_allowed(parsed)
            is_loopback = self._is_loopback_host(parsed.hostname or "")

            hop_kwargs = dict(kwargs)
            if is_loopback and parsed.scheme == "http":
                hop_kwargs["ssl"] = False
            # Zero-Trust: un redirect a OTRO host no debe arrastrar las credenciales
            # que el caller envió al host original.
            if hop > 0 and (parsed.hostname or "").lower() != original_host and hop_kwargs.get("headers"):
                hop_kwargs["headers"] = _strip_sensitive_headers(hop_kwargs["headers"])

            try:
                response = await session.request(method, current_url, **hop_kwargs)
            except TimeoutError as _exc:
                logger.error("Timeout al contactar %s", url_sin_secretos(current_url))
                raise NetworkGatewayTimeoutError(
                    f"La petición a {url_sin_secretos(current_url)} excedió el tiempo límite."
                ) from _exc

            if response.status in (301, 302, 303, 307, 308):
                redirect_url = response.headers.get("Location")
                if not redirect_url:
                    return response
                # Resolve relative URLs before the next authorize() call
                if not urlparse(redirect_url).netloc:
                    base = urlparse(current_url)
                    redirect_url = f"{base.scheme}://{base.netloc}{redirect_url}"
                current_url = redirect_url
                logger.debug("Following redirect hop %d: %s", hop + 1, url_sin_secretos(current_url))
                # Release the redirect response body before issuing the next request.
                response.release()
                continue

            return response

        raise EgressViolationError(
            f"Maximum redirect limit ({max_redirects}) exceeded for URL: {url_sin_secretos(url)}"
        )

    async def validate_redirection_chain(self, url: str, history: list[str]) -> None:
        """Explicit validation for a chain of URLs (SSRF Protection)."""
        for hop_url in history:
            await self.authorize("GET", hop_url)
            parsed = urlparse(hop_url)
            if parsed.scheme != "https":
                raise EgressViolationError(f"Non-HTTPS hop detected: {url_sin_secretos(hop_url)}")

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _is_loopback_host(self, hostname: str) -> bool:
        if not hostname:
            return False
        hostname_lower = hostname.lower()
        if hostname_lower in ("localhost", "127.0.0.1", "::1"):
            return True
        try:
            addr = ipaddress.ip_address(hostname_lower)
            return addr.is_loopback
        except ValueError:
            return False

    def _check_scheme_allowed(self, parsed: ParseResult) -> None:
        """Allow HTTPS everywhere, HTTP only for explicit loopback targets."""
        if parsed.scheme == "https":
            return
        if parsed.scheme == "http" and self._is_loopback_host(parsed.hostname or ""):
            return
        raise EgressViolationError(f"Insecure scheme '{parsed.scheme}' blocked: {url_sin_secretos(parsed.geturl())}")

    def _matching_pattern(self, hostname: str) -> str | None:
        """Return the first allow-list pattern that matches *hostname*, or None.

        Pattern semantics (strict DNS-aware, replaces the former glob/fnmatch logic):

        - ``"*.example.com"``  — wildcard prefix: matches ``"api.example.com"`` and
          ``"a.b.example.com"`` (any depth), but NOT ``"example.com"`` (base domain)
          and NOT ``"evil.example.com.attacker.com"`` (superdomain injection).
        - ``"example.com"``    — exact match only; subdomains do NOT match.

        Matching is case-insensitive (DNS hostnames are case-insensitive, RFC 4343).
        The *hostname* argument is normalised to lowercase internally.

        Malformed patterns (e.g. bare ``"*"`` or dotless literals) are handled
        gracefully: ``"*"`` will never match as a wildcard (it lacks the ``*.`` prefix)
        and will only match the literal string ``"*"``; dotless literals match exactly.

        Returns:
            The matched pattern string from the allow-list, or ``None`` if no
            pattern matches *hostname*.
        """
        hostname_lower = hostname.lower()
        for pattern in self._policy.allowed_hosts:
            pattern_lower = pattern.lower()
            if pattern_lower.startswith("*."):
                base_domain = pattern_lower[2:]  # "example.com"
                # Must end with ".example.com" (dot + base) — subdomain only
                if hostname_lower.endswith("." + base_domain):
                    return pattern
            else:
                # Exact match (case-insensitive)
                if hostname_lower == pattern_lower:
                    return pattern
        return None

    def _check_host_allowed(self, hostname: str) -> None:
        if self._matching_pattern(hostname) is None:
            raise EgressViolationError(f"Host '{hostname}' is not in the allow-list")

    def _check_method_allowed(self, method: str, hostname: str) -> None:
        pattern = self._matching_pattern(hostname)
        if pattern is None:
            return  # already caught by _check_host_allowed
        allowed = self._policy.allowed_methods.get(pattern)
        if allowed is not None and method not in allowed:
            raise EgressViolationError(f"Method '{method}' is not allowed for host pattern '{pattern}'")

    def _check_telegram_path(self, hostname: str, path: str) -> None:
        """Ensure Telegram requests go through /bot<token>/…."""
        if hostname == "api.telegram.org" and not path.startswith(self._policy.telegram_path_prefix):
            raise EgressViolationError(
                f"Telegram path '{url_sin_secretos(path)}' does not start with '{self._policy.telegram_path_prefix}'"
            )
