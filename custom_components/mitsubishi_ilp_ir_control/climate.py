"""Climate platform for Mitsubishi ILP IR Control."""

from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed

from .api import (
    MitsubishiIlpApiClient,
    MitsubishiIlpAuthError,
    MitsubishiIlpConnectionError,
    MitsubishiIlpSSLError,
)
from .const import CONF_ENTITY_UNIQUE_ID, CONF_HOST, DOMAIN

_LOGGER = logging.getLogger(__name__)

COMMAND_DEBOUNCE_DELAY = 0.5

SUPPORT_FLAGS = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.FAN_MODE
    | ClimateEntityFeature.SWING_MODE
    | ClimateEntityFeature.SWING_HORIZONTAL_MODE
    | ClimateEntityFeature.TURN_ON
    | ClimateEntityFeature.TURN_OFF
)

# Fan mode mappings
FAN_MODE_DISPLAY_TO_INTERNAL = {
    "Auto": "auto",
    "Low": "low",
    "Medium": "med",
    "High": "high",
}
FAN_MODE_INTERNAL_TO_DISPLAY = {v: k for k, v in FAN_MODE_DISPLAY_TO_INTERNAL.items()}
FAN_MODE_LOOKUP = {
    **{k.lower(): v for k, v in FAN_MODE_DISPLAY_TO_INTERNAL.items()},
    **{v.lower(): v for v in FAN_MODE_DISPLAY_TO_INTERNAL.values()},
}

# Vertical swing mode mappings
SWING_MODE_DISPLAY_TO_INTERNAL = {
    "Auto": "auto",
    "Top": "top",
    "Middle Top": "middle_top",
    "Middle": "middle",
    "Middle Bottom": "middle_bottom",
    "Bottom": "bottom",
    "Swing": "swing",
}
SWING_MODE_INTERNAL_TO_DISPLAY = {v: k for k, v in SWING_MODE_DISPLAY_TO_INTERNAL.items()}
SWING_MODE_LOOKUP = {
    **{k.lower(): v for k, v in SWING_MODE_DISPLAY_TO_INTERNAL.items()},
    **{v.lower(): v for v in SWING_MODE_DISPLAY_TO_INTERNAL.values()},
}

# Horizontal swing mode mappings
SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL = {
    "Not Set": "not_set",
    "Left": "left",
    "Middle Left": "middle_left",
    "Middle": "middle",
    "Middle Right": "middle_right",
    "Right": "right",
    "Swing": "swing",
}
SWING_HORIZ_MODE_INTERNAL_TO_DISPLAY = {
    v: k for k, v in SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.items()
}
SWING_HORIZ_MODE_LOOKUP = {
    **{k.lower(): v for k, v in SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.items()},
    **{v.lower(): v for v in SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.values()},
}


class MitsubishiIlpIrControl(ClimateEntity):
    """Mitsubishi ILP IR Control climate entity."""

    _attr_enable_turn_on_off_backwards_compatibility = False

    def __init__(self, entry: ConfigEntry, client: MitsubishiIlpApiClient) -> None:
        """Initialize the air pump entity."""
        _LOGGER.debug("Initializing Mitsubishi ILP IR Control entity")
        self._entry = entry
        self._client = client
        self._host = entry.data[CONF_HOST]
        self._hvac_mode = HVACMode.OFF
        self._target_temperature = 21
        self._current_temperature = None
        self._attr_precision = PRECISION_WHOLE
        self._attr_target_temperature_step = 1.0
        self._attr_min_temp = 16
        self._attr_max_temp = 31
        self._fan_mode = "auto"
        self._swing_mode = "middle_top"
        self._swing_horizontal_mode = "middle"
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        # Preserve legacy unique_id across IP migrations if present
        self._attr_unique_id = entry.data.get(
            CONF_ENTITY_UNIQUE_ID, f"mitsubishi_ilp_ir_control_{entry.entry_id}"
        )
        self._attr_name = "Mitsubishi ILP IR Control"
        self._attr_available = True
        self._debounce_task: asyncio.Task | None = None
        self._sending_command: bool = False
        self._pending_explicit_off: bool = False
        self._last_command_time: float = 0.0
        self._initialized: bool = False
        self._send_lock = asyncio.Lock()

    @property
    def device_info(self):
        """Return device information to link entity to a device."""
        return {
            "identifiers": {(DOMAIN, self._attr_unique_id)},
            "name": "Mitsubishi ILP IR Control",
            "manufacturer": "@anttitane",
            "model": "Smart AC",
            "sw_version": "2.0.0",
        }

    @property
    def name(self):
        return "Mitsubishi ILP IR Control"

    @property
    def hvac_modes(self):
        return [HVACMode.OFF, HVACMode.COOL, HVACMode.HEAT]

    @property
    def hvac_mode(self):
        return self._hvac_mode

    @property
    def supported_features(self):
        return SUPPORT_FLAGS

    @property
    def native_target_temperature(self):
        return self._target_temperature

    @property
    def native_current_temperature(self):
        return self._current_temperature

    # FAN MODES
    @property
    def fan_modes(self):
        return list(FAN_MODE_DISPLAY_TO_INTERNAL.keys())

    @property
    def fan_mode(self):
        return FAN_MODE_INTERNAL_TO_DISPLAY.get(self._fan_mode, "Auto")

    async def async_set_fan_mode(self, fan_mode):
        internal_fan_mode = (
            FAN_MODE_LOOKUP.get(str(fan_mode).strip().lower())
            if fan_mode is not None
            else None
        )
        if internal_fan_mode is None:
            _LOGGER.warning("Invalid fan mode: %s", fan_mode)
            return
        self._fan_mode = internal_fan_mode
        self._schedule_send_command()

    # SWING MODES (VERTICAL)
    @property
    def swing_modes(self):
        return list(SWING_MODE_DISPLAY_TO_INTERNAL.keys())

    @property
    def swing_mode(self):
        return SWING_MODE_INTERNAL_TO_DISPLAY.get(self._swing_mode, "Auto")

    async def async_set_swing_mode(self, swing_mode):
        internal_mode = (
            SWING_MODE_LOOKUP.get(str(swing_mode).strip().lower())
            if swing_mode is not None
            else None
        )
        if internal_mode is not None:
            self._swing_mode = internal_mode
            self._schedule_send_command()
        else:
            _LOGGER.warning("Invalid swing mode: %s", swing_mode)

    # SWING MODES (HORIZONTAL)
    @property
    def swing_horizontal_modes(self):
        return list(SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.keys())

    @property
    def swing_horizontal_mode(self):
        return SWING_HORIZ_MODE_INTERNAL_TO_DISPLAY.get(self._swing_horizontal_mode, "Not Set")

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode):
        internal_horiz_mode = (
            SWING_HORIZ_MODE_LOOKUP.get(str(swing_horizontal_mode).strip().lower())
            if swing_horizontal_mode is not None
            else None
        )
        if internal_horiz_mode is not None:
            self._swing_horizontal_mode = internal_horiz_mode
            self._schedule_send_command()
        else:
            _LOGGER.warning("Invalid swing horizontal mode: %s", swing_horizontal_mode)

    # SET TEMPERATURE / HVAC MODE
    async def async_set_temperature(self, **kwargs):
        changed = False
        if ATTR_HVAC_MODE in kwargs:
            hvac_mode = kwargs[ATTR_HVAC_MODE]
            if hvac_mode in self.hvac_modes:
                self._hvac_mode = hvac_mode
                changed = True
            else:
                _LOGGER.warning("Invalid HVAC mode in set_temperature: %s", hvac_mode)

        if ATTR_TEMPERATURE in kwargs:
            self._target_temperature = int(round(float(kwargs[ATTR_TEMPERATURE])))
            changed = True

        if changed:
            self._schedule_send_command(
                explicit_off=(kwargs.get(ATTR_HVAC_MODE) == HVACMode.OFF)
            )

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode in self.hvac_modes:
            self._hvac_mode = hvac_mode
            self._schedule_send_command(explicit_off=(hvac_mode == HVACMode.OFF))
        else:
            _LOGGER.warning("Invalid HVAC mode: %s", hvac_mode)

    async def async_turn_on(self):
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self):
        await self.async_set_hvac_mode(HVACMode.OFF)

    # COMMAND SENDER (DEBOUNCED)
    def _is_command_pending(self) -> bool:
        return (
            (self._debounce_task is not None and not self._debounce_task.done())
            or self._sending_command
        )

    def _schedule_send_command(self, explicit_off: bool = False) -> None:
        self._last_command_time = time.monotonic()
        if explicit_off:
            self._pending_explicit_off = True
        elif self._hvac_mode in (HVACMode.HEAT, HVACMode.COOL):
            self._pending_explicit_off = False

        if self._debounce_task is not None and not self._debounce_task.done():
            self._debounce_task.cancel()

        self._debounce_task = asyncio.create_task(self._async_debounced_send())

    async def _async_debounced_send(self) -> None:
        try:
            await asyncio.sleep(COMMAND_DEBOUNCE_DELAY)
        except asyncio.CancelledError:
            return

        explicit_off = self._pending_explicit_off
        self._pending_explicit_off = False

        if self._hvac_mode == HVACMode.OFF and not explicit_off:
            _LOGGER.debug(
                "Updated staged settings while HVAC mode is OFF (temp=%s, fan=%s); skipping IR send",
                self._target_temperature,
                self._fan_mode,
            )
            self.async_write_ha_state()
            return

        self._sending_command = True
        try:
            async with self._send_lock:
                await self._async_send_command()
        finally:
            self._last_command_time = time.monotonic()
            self._sending_command = False
            self.async_write_ha_state()

    async def _async_send_command(self) -> None:
        """Send command to FastAPI server asynchronously."""
        data = {
            "temperature": int(round(float(self._target_temperature))),
            "fan_speed": self._fan_mode,
            "vertical_mode": self._swing_mode,
            "horizontal_mode": self._swing_horizontal_mode,
        }

        try:
            if self._hvac_mode == HVACMode.COOL:
                response_data = await self._client.async_send_command("cool", data)
            elif self._hvac_mode == HVACMode.HEAT:
                response_data = await self._client.async_send_command("heat", data)
            else:
                response_data = await self._client.async_turn_off()
            self._attr_available = True
            _LOGGER.info("Sent command: %s", response_data.get("message", response_data.get("status")))
        except MitsubishiIlpAuthError as exc:
            _LOGGER.error("Authentication failed while sending command: %s", exc)
            self._attr_available = False
            self._entry.async_start_reauth(self.hass)
        except (MitsubishiIlpSSLError, MitsubishiIlpConnectionError) as exc:
            _LOGGER.error("Error sending command: %s", exc)
            self._attr_available = False

    async def async_update(self) -> None:
        """Fetch state and room temperature from the backend API."""
        if self._is_command_pending():
            _LOGGER.debug("Skipping poll update because a command is pending or in flight")
            return

        poll_start = time.monotonic()
        try:
            state_data = await self._client.async_get_state()
            self._attr_available = True

            if self._is_command_pending() or poll_start < self._last_command_time:
                _LOGGER.debug("Ignoring state poll result because a command occurred during poll")
            elif state_data.get("status") == "success" and state_data.get("details"):
                details = state_data["details"]
                is_off = details.get("power") is False

                if is_off:
                    self._hvac_mode = HVACMode.OFF
                elif details.get("mode") == "cool":
                    self._hvac_mode = HVACMode.COOL
                elif details.get("mode") == "heat":
                    self._hvac_mode = HVACMode.HEAT

                if not is_off or not self._initialized:
                    if details.get("temperature"):
                        self._target_temperature = int(round(float(details["temperature"])))
                    if details.get("fan_speed"):
                        self._fan_mode = details["fan_speed"]
                    if details.get("vertical_mode"):
                        self._swing_mode = details["vertical_mode"]
                    if details.get("horizontal_mode"):
                        self._swing_horizontal_mode = details["horizontal_mode"]

                self._initialized = True

            temp_data = await self._client.async_get_room_temperature()
            if temp_data.get("status") == "success" and temp_data.get("details"):
                if "temperature" in temp_data["details"]:
                    self._current_temperature = temp_data["details"]["temperature"]
        except MitsubishiIlpAuthError as exc:
            self._attr_available = False
            raise ConfigEntryAuthFailed("Invalid API token") from exc
        except (MitsubishiIlpSSLError, MitsubishiIlpConnectionError) as exc:
            self._attr_available = False
            _LOGGER.error("Error fetching data from API: %s", exc)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities):
    """Set up the Mitsubishi ILP IR Control climate entity."""
    client: MitsubishiIlpApiClient = hass.data[DOMAIN][entry.entry_id]
    entity = MitsubishiIlpIrControl(entry, client)
    async_add_entities([entity], True)
