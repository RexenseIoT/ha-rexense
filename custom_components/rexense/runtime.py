"""Shared state for the switch platform and an individual gateway's panel."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from aiorexense import (
    RexenseAuthenticationError,
    RexenseConnectionError,
    RexenseGateway,
)

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .metadata import EndpointMetadataSync


@dataclass
class RexenseData:
    """Use the entry's authenticated SDK connection for management requests."""

    hass: HomeAssistant
    entry: ConfigEntry
    gateway: RexenseGateway
    gateway_device_id: str
    gateway_updated_at: datetime = field(default_factory=dt_util.utcnow)
    removing_devices: set[str] = field(default_factory=set)
    metadata_sync: EndpointMetadataSync = field(init=False)

    def __post_init__(self) -> None:
        self.metadata_sync = EndpointMetadataSync(self)
        self.entry.async_on_unload(self.gateway.subscribe(self._async_check_reconnect))
        # A reconnect can finish before HA has finished loading the platforms.
        self.entry.async_on_unload(
            self.entry.async_on_state_change(self._async_check_reconnect)
        )

    @callback
    def _async_check_reconnect(self) -> None:
        """The SDK stops reconnecting when the gateway rejects its key."""
        if isinstance(self.gateway.last_error, RexenseAuthenticationError):
            self._async_start_reauth()

    @callback
    def _async_start_reauth(self) -> None:
        """Ignore late notifications from an old or shutting down connection."""
        if (
            self.entry.state is ConfigEntryState.LOADED
            and self.entry.runtime_data is self
            and not self.hass.is_stopping
        ):
            self.entry.async_start_reauth(self.hass)

    @contextmanager
    def handle_auth_errors(self) -> Iterator[None]:
        """Request new credentials without replaying a rejected command."""
        try:
            yield
        except RexenseAuthenticationError:
            self._async_start_reauth()
            raise

    async def async_request(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Issue a request only after the SDK has verified the gateway identity."""
        if not self.gateway.connected:
            raise RexenseConnectionError("Gateway is disconnected")
        with self.handle_auth_errors():
            return await self.gateway.client.async_request(method, params)

    async def async_refresh_inventory(self) -> None:
        """Read a new snapshot and reconcile the confirmed endpoint metadata."""
        if not self.gateway.connected:
            raise RexenseConnectionError("Gateway is disconnected")
        with self.handle_auth_errors():
            await self.gateway.async_refresh_inventory()
        self.metadata_sync.async_reconcile(refresh=True)

    async def async_stop(self) -> None:
        """Cancel queued registry edits before closing the underlying connection."""
        await self.metadata_sync.async_shutdown()
        await self.gateway.async_stop()


type RexenseConfigEntry = ConfigEntry[RexenseData]
