"""Async HTTP client for Mitsubishi ILP IR Control API."""

from __future__ import annotations

import ipaddress
import re
import ssl
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DEFAULT_TIMEOUT

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*\.?$"
)


class MitsubishiIlpError(Exception):
    """Base error for Mitsubishi ILP API."""


class MitsubishiIlpConnectionError(MitsubishiIlpError):
    """Raised when the controller cannot be reached or returns an unexpected error."""


class MitsubishiIlpAuthError(MitsubishiIlpError):
    """Raised when authentication fails (HTTP 401/403)."""


class MitsubishiIlpSSLError(MitsubishiIlpError):
    """Raised when TLS/SSL verification or handshake fails."""


class InvalidHostError(MitsubishiIlpError):
    """Raised when the provided host is not a valid IP address or hostname."""


class InvalidCACertError(MitsubishiIlpError):
    """Raised when a custom CA certificate PEM cannot be parsed."""


def validate_host(host: str) -> str:
    """Validate and normalize host (IPv4, IPv6, or RFC hostname — no scheme/path)."""
    cleaned = (host or "").strip()
    if not cleaned or any(ch in cleaned for ch in ("/", " ", "@", "?", "#", "\\")):
        raise InvalidHostError("Host must be a valid IP address or hostname without scheme or path")
    # Strip brackets if IPv6 literal was provided like [::1]
    bare = cleaned[1:-1] if cleaned.startswith("[") and cleaned.endswith("]") else cleaned
    try:
        ipaddress.ip_address(bare)
        return bare
    except ValueError:
        pass
    if _HOSTNAME_RE.match(cleaned):
        return cleaned
    raise InvalidHostError("Host must be a valid IP address or hostname")


def build_ssl_param_sync(
    use_ssl: bool, verify_ssl: bool, ca_cert: str | None
) -> ssl.SSLContext | bool:
    """Build aiohttp `ssl` parameter (blocking when parsing CA PEM; run in executor)."""
    if not use_ssl:
        return False
    if not verify_ssl:
        return False
    pem = (ca_cert or "").strip()
    if pem:
        try:
            ctx = ssl.create_default_context(cadata=pem)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            return ctx
        except (ssl.SSLError, ValueError) as exc:
            raise InvalidCACertError(f"Invalid CA certificate PEM: {exc}") from exc
    return True


async def async_build_ssl_param(
    hass: HomeAssistant, use_ssl: bool, verify_ssl: bool, ca_cert: str | None
) -> ssl.SSLContext | bool:
    """Build aiohttp `ssl` parameter off the event loop."""
    return await hass.async_add_executor_job(
        build_ssl_param_sync, use_ssl, verify_ssl, ca_cert
    )


class MitsubishiIlpApiClient:
    """Managed async client for the Mitsubishi ILP IR Control FastAPI service."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        port: int,
        use_ssl: bool,
        ssl_param: ssl.SSLContext | bool,
        api_key: str,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        self._hass = hass
        self.host = host
        self.port = port
        self.use_ssl = use_ssl
        self._ssl_param = ssl_param
        self._api_key = api_key
        self._timeout = aiohttp.ClientTimeout(total=timeout)

        scheme = "https" if use_ssl else "http"
        host_fmt = f"[{host}]" if ":" in host else host
        self._base_url = f"{scheme}://{host_fmt}:{port}"

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    async def _request(
        self, method: str, path: str, json_body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        session = async_get_clientsession(self._hass)
        url = f"{self._base_url}{path}"
        try:
            async with session.request(
                method,
                url,
                json=json_body,
                headers=self._headers(),
                ssl=self._ssl_param if self.use_ssl else False,
                timeout=self._timeout,
            ) as response:
                if response.status in (401, 403):
                    raise MitsubishiIlpAuthError(
                        f"Authentication failed with HTTP {response.status}"
                    )
                if response.status >= 400:
                    raise MitsubishiIlpConnectionError(
                        f"Controller returned HTTP {response.status}"
                    )
                return await response.json()
        except (
            aiohttp.ClientSSLError,
            aiohttp.ClientConnectorSSLError,
            aiohttp.ClientConnectorCertificateError,
            ssl.SSLError,
        ) as exc:
            raise MitsubishiIlpSSLError(f"TLS verification failed: {exc}") from exc
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise MitsubishiIlpConnectionError(f"Connection failed: {exc}") from exc
        except ValueError as exc:
            raise MitsubishiIlpConnectionError("Invalid JSON response from controller") from exc

    async def async_get_state(self) -> dict[str, Any]:
        return await self._request("GET", "/air_pump/state/")

    async def async_get_room_temperature(self) -> dict[str, Any]:
        return await self._request("GET", "/air_pump/room_temperature/")

    async def async_turn_off(self) -> dict[str, Any]:
        return await self._request("POST", "/air_pump/off/", json_body={})

    async def async_send_command(self, mode: str, data: dict[str, Any]) -> dict[str, Any]:
        endpoint = "/air_pump/cool/" if mode == "cool" else "/air_pump/heat/"
        return await self._request("POST", endpoint, json_body=data)
