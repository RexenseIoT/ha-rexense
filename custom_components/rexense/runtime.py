"""Shared state for the switch platform and an individual gateway's panel."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from aiorexense import RexenseConnectionError, RexenseGateway

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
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

    async def async_request(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Issue a request only after the SDK has verified the gateway identity."""
        if not self.gateway.connected:
            raise RexenseConnectionError("Gateway is disconnected")
        return await self.gateway.client.async_request(method, params)

    async def async_refresh_inventory(self) -> None:
        """Read a new snapshot and reconcile the confirmed endpoint metadata."""
        if not self.gateway.connected:
            raise RexenseConnectionError("Gateway is disconnected")
        await self.gateway.async_refresh_inventory()
        self.metadata_sync.async_reconcile(refresh=True)

    async def async_stop(self) -> None:
        """Cancel queued registry edits before closing the underlying connection."""
        await self.metadata_sync.async_shutdown()
        await self.gateway.async_stop()


type RexenseConfigEntry = ConfigEntry[RexenseData]
