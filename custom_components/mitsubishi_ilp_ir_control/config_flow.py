"""Config flow for Mitsubishi ILP IR Control."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    InvalidCACertError,
    InvalidHostError,
    MitsubishiIlpApiClient,
    MitsubishiIlpAuthError,
    MitsubishiIlpConnectionError,
    MitsubishiIlpSSLError,
    async_build_ssl_param,
    validate_host,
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


def _build_schema(defaults: dict[str, Any], require_api_key: bool = True) -> vol.Schema:
    api_key_field = (
        vol.Required(CONF_API_KEY)
        if require_api_key
        else vol.Optional(CONF_API_KEY, default="")
    )
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): vol.All(
                vol.Coerce(int), vol.Range(min=1, max=65535)
            ),
            vol.Required(CONF_USE_SSL, default=defaults.get(CONF_USE_SSL, DEFAULT_USE_SSL)): bool,
            vol.Required(
                CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)
            ): bool,
            vol.Optional(CONF_CA_CERT, default=defaults.get(CONF_CA_CERT, "")): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT, multiline=True)
            ),
            api_key_field: TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
        }
    )


class MitsubishiIlpIrControlConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Mitsubishi ILP IR Control."""

    VERSION = 2

    async def _async_validate_input(
        self, user_input: dict[str, Any], existing_api_key: str = ""
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        errors: dict[str, str] = {}

        try:
            host = validate_host(user_input[CONF_HOST])
        except InvalidHostError:
            errors[CONF_HOST] = "invalid_host"
            return None, errors

        port = int(user_input.get(CONF_PORT, DEFAULT_PORT))
        use_ssl = bool(user_input.get(CONF_USE_SSL, DEFAULT_USE_SSL))
        verify_ssl = bool(user_input.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL))
        ca_cert = (user_input.get(CONF_CA_CERT) or "").strip()
        api_key = (user_input.get(CONF_API_KEY) or "").strip() or existing_api_key

        try:
            ssl_param = await async_build_ssl_param(self.hass, use_ssl, verify_ssl, ca_cert)
        except InvalidCACertError:
            errors[CONF_CA_CERT] = "invalid_ca_cert"
            return None, errors

        client = MitsubishiIlpApiClient(
            hass=self.hass,
            host=host,
            port=port,
            use_ssl=use_ssl,
            ssl_param=ssl_param,
            api_key=api_key,
        )

        try:
            await client.async_get_state()
        except MitsubishiIlpAuthError:
            errors["base"] = "invalid_auth"
        except MitsubishiIlpSSLError:
            errors["base"] = "ssl_error"
        except MitsubishiIlpConnectionError:
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error validating Mitsubishi ILP connection")
            errors["base"] = "unknown"

        if errors:
            return None, errors

        return {
            CONF_HOST: host,
            CONF_PORT: port,
            CONF_USE_SSL: use_ssl,
            CONF_VERIFY_SSL: verify_ssl,
            CONF_CA_CERT: ca_cert,
            CONF_API_KEY: api_key,
        }, errors

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Handle the initial setup step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            validated, errors = await self._async_validate_input(user_input)
            if validated is not None:
                await self.async_set_unique_id(f"{validated[CONF_HOST]}:{validated[CONF_PORT]}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Mitsubishi ILP ({validated[CONF_HOST]})",
                    data=validated,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=_build_schema(user_input or {}, require_api_key=True),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle reconfiguration (e.g. changing IP, TLS CA cert, or rotating API key)."""
        reconfigure_entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            existing_key = reconfigure_entry.data.get(CONF_API_KEY, "")
            validated, errors = await self._async_validate_input(
                user_input, existing_api_key=existing_key
            )
            if validated is not None:
                # Preserve entity unique_id across IP/port migrations
                if CONF_ENTITY_UNIQUE_ID in reconfigure_entry.data:
                    validated[CONF_ENTITY_UNIQUE_ID] = reconfigure_entry.data[
                        CONF_ENTITY_UNIQUE_ID
                    ]
                return self.async_update_reload_and_abort(
                    reconfigure_entry,
                    title=f"Mitsubishi ILP ({validated[CONF_HOST]})",
                    data_updates=validated,
                )

        defaults = user_input if user_input is not None else dict(reconfigure_entry.data)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_build_schema(defaults, require_api_key=False),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Handle re-authentication when the API token is rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm updated credentials/TLS settings during re-authentication."""
        reauth_entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            validated, errors = await self._async_validate_input(user_input)
            if validated is not None:
                if CONF_ENTITY_UNIQUE_ID in reauth_entry.data:
                    validated[CONF_ENTITY_UNIQUE_ID] = reauth_entry.data[
                        CONF_ENTITY_UNIQUE_ID
                    ]
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    title=f"Mitsubishi ILP ({validated[CONF_HOST]})",
                    data_updates=validated,
                )

        defaults = user_input if user_input is not None else dict(reauth_entry.data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_build_schema(defaults, require_api_key=True),
            errors=errors,
        )
