"""The Mitsubishi ILP IR Control integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr

from .api import (
    InvalidCACertError,
    MitsubishiIlpApiClient,
    MitsubishiIlpAuthError,
    MitsubishiIlpConnectionError,
    MitsubishiIlpSSLError,
    async_build_ssl_param,
)
from .const import (
    CONF_API_KEY,
    CONF_CA_CERT,
    CONF_ENTITY_UNIQUE_ID,
    CONF_HOST,
    CONF_PORT,
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_PORT,
    DEFAULT_USE_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["climate"]


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old v1 config entry (host-only HTTP) to v2 (HTTPS + Bearer token)."""
    if config_entry.version == 1:
        _LOGGER.info(
            "Migrating Mitsubishi ILP IR Control config entry %s from v1 to v2",
            config_entry.entry_id,
        )
        old_data = dict(config_entry.data)
        host = old_data.get(CONF_HOST, "")
        new_data = {
            CONF_HOST: host,
            CONF_PORT: old_data.get(CONF_PORT, 8000),
            CONF_USE_SSL: old_data.get(CONF_USE_SSL, False),
            CONF_VERIFY_SSL: old_data.get(CONF_VERIFY_SSL, True),
            CONF_CA_CERT: old_data.get(CONF_CA_CERT, ""),
            CONF_API_KEY: old_data.get(CONF_API_KEY, ""),
            # Preserve existing entity unique_id so changing host IP keeps entity history
            CONF_ENTITY_UNIQUE_ID: f"mitsubishi_ilp_ir_control_{host}"
            if host
            else config_entry.entry_id,
        }
        hass.config_entries.async_update_entry(config_entry, data=new_data, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Mitsubishi ILP IR Control from a config entry."""
    host = entry.data[CONF_HOST]
    port = int(entry.data.get(CONF_PORT, DEFAULT_PORT))
    use_ssl = bool(entry.data.get(CONF_USE_SSL, DEFAULT_USE_SSL))
    verify_ssl = bool(entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL))
    ca_cert = entry.data.get(CONF_CA_CERT, "")
    api_key = entry.data.get(CONF_API_KEY, "")

    try:
        ssl_param = await async_build_ssl_param(hass, use_ssl, verify_ssl, ca_cert)
    except InvalidCACertError as exc:
        raise ConfigEntryNotReady(f"Invalid CA certificate configured: {exc}") from exc

    client = MitsubishiIlpApiClient(
        hass=hass,
        host=host,
        port=port,
        use_ssl=use_ssl,
        ssl_param=ssl_param,
        api_key=api_key,
    )

    try:
        await client.async_get_state()
    except MitsubishiIlpAuthError as exc:
        raise ConfigEntryAuthFailed("Invalid API token; please re-authenticate") from exc
    except (MitsubishiIlpSSLError, MitsubishiIlpConnectionError) as exc:
        raise ConfigEntryNotReady(f"Unable to connect to Mitsubishi ILP controller: {exc}") from exc

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = client
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow removing orphaned/stale devices associated with this config entry."""
    active_identifier = config_entry.data.get(
        CONF_ENTITY_UNIQUE_ID, f"mitsubishi_ilp_ir_control_{config_entry.entry_id}"
    )
    return (DOMAIN, active_identifier) not in device_entry.identifiers
