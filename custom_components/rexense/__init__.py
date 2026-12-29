"""The Rexense integration."""

from aiorexense import (
    RexenseAuthenticationError,
    RexenseError,
    RexenseGateway,
    UnsupportedTaxonomyError,
)

from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, MANUFACTURER
from .management import gateway_web_url
from .panel import async_register_panel
from .runtime import RexenseConfigEntry, RexenseData

PLATFORMS = [Platform.SWITCH]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register one management panel shared by all configured gateways."""
    await async_register_panel(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: RexenseConfigEntry) -> None:
    """Connect to a gateway and set up its switches."""
    gateway = RexenseGateway(
        async_get_clientsession(hass),
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data[CONF_API_KEY],
        use_ssl=entry.data[CONF_SSL],
        verify_ssl=entry.data[CONF_VERIFY_SSL],
        expected_gateway_id=entry.unique_id,
    )
    try:
        await gateway.async_start()
    except RexenseAuthenticationError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except UnsupportedTaxonomyError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="unsupported_gateway"
        ) from err
    except RexenseError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err

    try:
        system = gateway.gateway.get("system", {})
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, str(gateway.unique_id))},
            name=f"Rexense {system.get('model', 'gateway')}",
            manufacturer=MANUFACTURER,
            model=system.get("model"),
            hw_version=system.get("hw_version"),
            sw_version=system.get("sw_version"),
            serial_number=system.get("sn"),
            configuration_url=gateway_web_url(entry),
        )
        entry.runtime_data = RexenseData(hass, entry, gateway, device.id)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        entry.runtime_data.metadata_sync.async_start()
    except BaseException:
        await gateway.async_stop()
        raise

    async def async_stop(event: Event) -> None:
        """Close the connection before Home Assistant closes its shared session."""
        await entry.runtime_data.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_stop)
    )


async def async_unload_entry(hass: HomeAssistant, entry: RexenseConfigEntry) -> None:
    """Unload the switches and close the gateway connection."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.async_stop()
