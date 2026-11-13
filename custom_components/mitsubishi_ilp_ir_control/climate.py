import asyncio
import logging
import time
import aiohttp
import async_timeout
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from .const import DOMAIN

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
    "High": "high"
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
    "Swing": "swing"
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
    "Swing": "swing"
}
SWING_HORIZ_MODE_INTERNAL_TO_DISPLAY = {
    v: k for k, v in SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.items()
}
SWING_HORIZ_MODE_LOOKUP = {
    **{k.lower(): v for k, v in SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.items()},
    **{v.lower(): v for v in SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.values()},
}


class MitsubishiIlpIrControl(ClimateEntity):
    _attr_enable_turn_on_off_backwards_compatibility = False

    def __init__(self, host):
        """Initialize the air pump."""
        _LOGGER.debug("Initializing Mitsubishi ILP IR Control entity")
        self._host = host
        self._hvac_mode = HVACMode.OFF
        self._target_temperature = 21
        self._current_temperature = None
        self._attr_precision = PRECISION_WHOLE
        self._attr_target_temperature_step = 1.0
        self._fan_mode = "auto"
        self._swing_mode = "middle_top"
        self._swing_horizontal_mode = "middle"
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_unique_id = f"mitsubishi_ilp_ir_control_{host}"
        self._attr_name = "Mitsubishi ILP IR Control"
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
            "identifiers": {(DOMAIN, self._host)},
            "name": "Mitsubishi ILP IR Control",
            "manufacturer": "@anttitane",
            "model": "Smart AC",
            "sw_version": "1.1",
        }

    @property
    def name(self):
        """Return the name of the climate entity."""
        return "Mitsubishi ILP IR Control"

    @property
    def hvac_modes(self):
        """Return available HVAC modes."""
        return [HVACMode.OFF, HVACMode.COOL, HVACMode.HEAT]

    @property
    def hvac_mode(self):
        """Return current HVAC mode."""
        return self._hvac_mode

    @property
    def supported_features(self):
        """Return supported features."""
        return SUPPORT_FLAGS

    @property
    def native_target_temperature(self):
        """Return the target temperature."""
        return self._target_temperature

    @property
    def native_current_temperature(self):
        """Return the current temperature."""
        return self._current_temperature

    #
    # FAN MODES
    #
    @property
    def fan_modes(self):
        """Return the list of fan modes to show in the UI."""
        return list(FAN_MODE_DISPLAY_TO_INTERNAL.keys())

    @property
    def fan_mode(self):
        """Return the *display* version of the current fan mode."""
        return FAN_MODE_INTERNAL_TO_DISPLAY.get(self._fan_mode, "Auto")

    async def async_set_fan_mode(self, fan_mode):
        """
        Translate the selected display fan mode (e.g. "Medium")
        back to internal value ("med") for sending to controller.
        """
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

    #
    # SWING MODES (VERTICAL)
    #
    @property
    def swing_modes(self):
        """Return available vertical swing modes (display labels)."""
        return list(SWING_MODE_DISPLAY_TO_INTERNAL.keys())

    @property
    def swing_mode(self):
        """Return the current vertical swing mode in display form."""
        return SWING_MODE_INTERNAL_TO_DISPLAY.get(self._swing_mode, "Auto")

    async def async_set_swing_mode(self, swing_mode):
        """Set the vertical swing mode from display label to internal value."""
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

    #
    # SWING MODES (HORIZONTAL)
    #
    @property
    def swing_horizontal_modes(self):
        """Return available horizontal swing modes (display labels)."""
        return list(SWING_HORIZ_MODE_DISPLAY_TO_INTERNAL.keys())

    @property
    def swing_horizontal_mode(self):
        """Return the current horizontal swing mode in display form."""
        return SWING_HORIZ_MODE_INTERNAL_TO_DISPLAY.get(self._swing_horizontal_mode, "Not Set")

    async def async_set_swing_horizontal_mode(self, swing_horizontal_mode):
        """Set the horizontal swing mode from display label to internal value."""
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

    #
    # SET TEMPERATURE / HVAC MODE
    #
    async def async_set_temperature(self, **kwargs):
        """Set the target temperature (and optionally HVAC mode)."""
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
        """Set the HVAC mode."""
        if hvac_mode in self.hvac_modes:
            self._hvac_mode = hvac_mode
            self._schedule_send_command(explicit_off=(hvac_mode == HVACMode.OFF))
        else:
            _LOGGER.warning("Invalid HVAC mode: %s", hvac_mode)

    async def async_turn_on(self):
        """Turn the climate entity on (defaults to heat)."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self):
        """Turn the climate entity off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    #
    # COMMAND SENDER (DEBOUNCED)
    #
    def _is_command_pending(self) -> bool:
        """Return True if a debounced command is waiting or currently being sent."""
        return (
            (self._debounce_task is not None and not self._debounce_task.done())
            or self._sending_command
        )

    def _schedule_send_command(self, explicit_off: bool = False) -> None:
        """Schedule a debounced command send so sequential script calls batch into one IR command."""
        self._last_command_time = time.monotonic()
        if explicit_off:
            self._pending_explicit_off = True
        elif self._hvac_mode in (HVACMode.HEAT, HVACMode.COOL):
            self._pending_explicit_off = False

        if self._debounce_task is not None and not self._debounce_task.done():
            self._debounce_task.cancel()

        self._debounce_task = asyncio.create_task(self._async_debounced_send())

    async def _async_debounced_send(self) -> None:
        """Wait briefly for sibling service calls, then transmit a single IR command."""
        try:
            await asyncio.sleep(COMMAND_DEBOUNCE_DELAY)
        except asyncio.CancelledError:
            return

        explicit_off = self._pending_explicit_off
        self._pending_explicit_off = False

        if self._hvac_mode == HVACMode.OFF and not explicit_off:
            _LOGGER.debug(
                "Updated staged settings while HVAC mode is OFF (temp=%s, fan=%s); skipping IR send until turned on",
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

    async def _async_send_command(self):
        """Send command to FastAPI server asynchronously."""
        url = f"http://{self._host}:8000/air_pump/"
        if self._hvac_mode == HVACMode.COOL:
            url += "cool/"
        elif self._hvac_mode == HVACMode.HEAT:
            url += "heat/"
        else:
            url += "off/"

        data = {
            "temperature": int(round(float(self._target_temperature))),
            "fan_speed": self._fan_mode,
            "vertical_mode": self._swing_mode,
            "horizontal_mode": self._swing_horizontal_mode
        }

        async with aiohttp.ClientSession() as session:
            try:
                async with session.post(url, json=data) as response:
                    response_data = await response.json()
                    _LOGGER.info("Sent command: %s", response_data)
            except aiohttp.ClientError as e:
                _LOGGER.error("Error sending command: %s", e)

    async def async_update(self):
        """Fetch state from the backend API."""
        if self._is_command_pending():
            _LOGGER.debug("Skipping poll update because a command is pending or in flight")
            return

        poll_start = time.monotonic()
        state_url = f"http://{self._host}:8000/air_pump/state/"
        temp_url = f"http://{self._host}:8000/air_pump/room_temperature/"
        
        async with aiohttp.ClientSession() as session:
            try:
                # Get current state
                async with session.get(state_url) as response:
                    if response.status == 200:
                        data = await response.json()
                        if self._is_command_pending() or poll_start < self._last_command_time:
                            _LOGGER.debug("Ignoring state poll result because a command occurred during poll")
                        elif data.get("status") == "success" and data.get("details"):
                            details = data["details"]
                            is_off = details.get("power") is False
                            
                            # Update power state and mode
                            if is_off:
                                self._hvac_mode = HVACMode.OFF
                            elif details.get("mode") == "cool":
                                self._hvac_mode = HVACMode.COOL
                            elif details.get("mode") == "heat":
                                self._hvac_mode = HVACMode.HEAT
                            
                            # Update other settings when powered on or during first initialization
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
                    else:
                        _LOGGER.error("Failed to fetch state, status code: %s", response.status)
                
                # Get room temperature
                async with session.get(temp_url) as response:
                    if response.status == 200:
                        data = await response.json()
                        if data.get("status") == "success" and data.get("details"):
                            if "temperature" in data["details"]:
                                self._current_temperature = data["details"]["temperature"]
                    else:
                        _LOGGER.error("Failed to fetch temperature, status code: %s", response.status)
            
            except aiohttp.ClientError as e:
                _LOGGER.error("Error fetching data from API: %s", e)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities):
    """Set up the Mitsubishi ILP IR Control climate entity."""
    _LOGGER.debug("async_setup_entry called for Mitsubishi ILP IR Control")
    host = entry.data.get("host")
    if not host:
        _LOGGER.error("No host provided for Mitsubishi ILP IR Control entity")
        return

    entity = MitsubishiIlpIrControl(host)
    _LOGGER.debug(f"Adding entity: {entity.name}")
    async_add_entities([entity], True)
