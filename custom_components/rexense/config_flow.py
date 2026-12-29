"""Config flow for Rexense gateways."""

from collections.abc import Mapping
import logging
from typing import Any, override

from aiorexense import (
    DEFAULT_GATEWAY_PORT,
    RexenseAuthenticationError,
    RexenseError,
    RexenseGateway,
    UnsupportedTaxonomyError,
    gateway_identity,
)
import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_API_KEY,
    CONF_HOST,
    CONF_PORT,
    CONF_SSL,
    CONF_VERIFY_SSL,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

API_KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Optional(CONF_PORT, default=DEFAULT_GATEWAY_PORT): probatio.Port(),
        probatio.Optional(CONF_API_KEY, default=""): API_KEY_SELECTOR,
        probatio.Optional(CONF_SSL, default=False): bool,
        probatio.Optional(CONF_VERIFY_SSL, default=True): bool,
    }
)
REAUTH_SCHEMA = probatio.Schema(
    {probatio.Optional(CONF_API_KEY, default=""): API_KEY_SELECTOR}
)


class RexenseConfigFlow(ConfigFlow, domain=DOMAIN):
    """Connect to one physical Rexense gateway."""

    VERSION = 1

    async def _async_validate_input(self, data: dict[str, Any]) -> dict[str, Any]:
        """Verify access to the inventory as well as the gateway information."""
        gateway = RexenseGateway(
            async_get_clientsession(self.hass),
            data[CONF_HOST],
            data[CONF_PORT],
            data[CONF_API_KEY],
            use_ssl=data[CONF_SSL],
            verify_ssl=data[CONF_VERIFY_SSL],
        )
        try:
            await gateway.async_connect()
            return gateway.gateway
        finally:
            await gateway.async_stop()

    async def _async_identify_gateway(
        self, data: dict[str, Any], errors: dict[str, str]
    ) -> dict[str, Any] | None:
        """Validate credentials and identify the gateway for either flow."""
        try:
            info = await self._async_validate_input(data)
            unique_id = gateway_identity(info)
        except RexenseAuthenticationError:
            errors["base"] = "invalid_auth"
        except UnsupportedTaxonomyError:
            errors["base"] = "unsupported_gateway"
        except (RexenseError, TimeoutError, ValueError):
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error connecting to Rexense")
            errors["base"] = "unknown"
        else:
            await self.async_set_unique_id(unique_id)
            return info
        return None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual setup."""
        errors: dict[str, str] = {}
        if user_input is not None and (
            info := await self._async_identify_gateway(user_input, errors)
        ):
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"Rexense {info.get('system', {}).get('model', 'gateway')}",
                data=user_input,
            )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                DATA_SCHEMA,
                {k: v for k, v in (user_input or {}).items() if k != CONF_API_KEY},
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for a replacement API key without displaying the previous one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update only the key after verifying the original gateway."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            updates = {CONF_API_KEY: user_input[CONF_API_KEY]}
            if await self._async_identify_gateway({**entry.data, **updates}, errors):
                self._abort_if_unique_id_mismatch()
                return self.async_update_reload_and_abort(
                    entry, data_updates=updates, reason="reauth_successful"
                )

        return self.async_show_form(
            step_id="reauth_confirm", data_schema=REAUTH_SCHEMA, errors=errors
        )
