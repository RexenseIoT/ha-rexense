"""Authenticated Home Assistant configuration panel for Rexense gateways."""

from collections.abc import Awaitable
from pathlib import Path
from typing import Any

import probatio
from aiorexense import RexenseAuthenticationError, RexenseConnectionError, RexenseError

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.loader import async_get_integration

from .const import DOMAIN
from .management import (
    PAIRING_MODES,
    async_device_inventory,
    async_pairing_status,
    async_refresh_gateway,
    async_remove_device,
    async_set_pairing,
    async_topology,
    gateway_summary,
    gateway_web_url,
    pairing_parameters,
    removable_device,
)
from .runtime import RexenseData


def _runtime(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> RexenseData | None:
    """Reject foreign, removed or unloaded entries before issuing any RPC."""
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN:
        connection.send_error(msg["id"], "not_found", "Rexense gateway not found")
        return None
    if entry.state is not ConfigEntryState.LOADED or not isinstance(
        getattr(entry, "runtime_data", None), RexenseData
    ):
        connection.send_error(msg["id"], "not_ready", "Rexense gateway is not loaded")
        return None
    return entry.runtime_data


async def _reply(
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    operation: Awaitable[dict[str, Any]],
) -> None:
    """Return protocol failures without logging request payloads or credentials."""
    try:
        result = await operation
    except RexenseAuthenticationError:
        connection.send_error(msg["id"], "auth_failed", "Gateway authentication failed")
    except RexenseConnectionError:
        connection.send_error(
            msg["id"],
            "cannot_connect",
            "Gateway connection failed; refresh to confirm its state",
        )
    except RexenseError as err:
        connection.send_error(msg["id"], "gateway_error", str(err))
    else:
        connection.send_result(msg["id"], result)


@callback
def _gateways(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Describe configured gateways without reading the devices or exposing credentials."""
    return [
        {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "web_url": gateway_web_url(entry),
            "loaded": entry.state is ConfigEntryState.LOADED,
            "reauth_required": any(entry.async_get_active_flows(hass, {SOURCE_REAUTH})),
            "state": entry.state.value,
        }
        for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    ]


@websocket_api.require_admin
@websocket_api.websocket_command({probatio.Required("type"): "rexense/gateways"})
@callback
def websocket_gateways(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """List configured gateways."""
    connection.send_result(msg["id"], _gateways(hass))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "rexense/gateways/subscribe"}
)
@callback
def websocket_subscribe_gateways(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Follow config entry transitions and reauth flows on loaded gateways."""
    gateways = _gateways(hass)

    @callback
    def send_changes() -> None:
        nonlocal gateways
        if (updated := _gateways(hass)) != gateways:
            gateways = updated
            connection.send_event(msg["id"], gateways)

    @callback
    def entry_changed(_change: ConfigEntryChange, entry: ConfigEntry) -> None:
        if entry.domain == DOMAIN:
            send_changes()

    @callback
    def flow_changed(_change: str, _flow_id: str) -> None:
        send_changes()

    unsubscribe_entries = async_dispatcher_connect(
        hass, SIGNAL_CONFIG_ENTRY_CHANGED, entry_changed
    )
    unsubscribe_flows = hass.config_entries.flow.async_subscribe_flow(flow_changed)

    @callback
    def unsubscribe() -> None:
        unsubscribe_entries()
        unsubscribe_flows()

    connection.subscriptions[msg["id"]] = unsubscribe
    connection.send_result(msg["id"])
    connection.send_event(msg["id"], gateways)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "rexense/gateway",
        probatio.Required("entry_id"): str,
        probatio.Optional("refresh", default=False): bool,
    }
)
@websocket_api.async_response
async def websocket_gateway(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Read cached or explicitly refreshed gateway information."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    if msg["refresh"]:
        await _reply(connection, msg, async_refresh_gateway(runtime))
        return
    connection.send_result(msg["id"], gateway_summary(runtime))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {probatio.Required("type"): "rexense/topology", probatio.Required("entry_id"): str}
)
@websocket_api.async_response
async def websocket_topology(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Read reported topology chains for the selected gateway."""
    if (runtime := _runtime(hass, connection, msg)) is not None:
        await _reply(connection, msg, async_topology(runtime))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "rexense/devices",
        probatio.Required("entry_id"): str,
        probatio.Optional("refresh", default=False): bool,
    }
)
@websocket_api.async_response
async def websocket_devices(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Read all child devices and their native Home Assistant entity links."""
    if (runtime := _runtime(hass, connection, msg)) is not None:
        await _reply(
            connection,
            msg,
            async_device_inventory(runtime, refresh=msg["refresh"]),
        )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "rexense/device/remove",
        probatio.Required("entry_id"): str,
        probatio.Required("mac"): str,
    }
)
@websocket_api.async_response
async def websocket_device_remove(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Remove a known child using the same command as the gateway WebUI."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    if not removable_device(runtime, msg["mac"]):
        connection.send_error(msg["id"], "invalid_device", "Device is not removable")
        return
    await _reply(connection, msg, async_remove_device(runtime, msg["mac"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "rexense/endpoint/update",
        probatio.Required("entry_id"): str,
        probatio.Required("addr"): str,
        probatio.Optional("lalias"): probatio.All(str, probatio.Length(max=255)),
        probatio.Optional("larea"): probatio.All(str, probatio.Length(max=255)),
    }
)
@websocket_api.async_response
async def websocket_endpoint_update(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Edit one logical endpoint without changing sibling names or areas."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return

    async def update() -> dict[str, Any]:
        await runtime.metadata_sync.async_set(
            msg["addr"], {key: msg[key] for key in ("lalias", "larea") if key in msg}
        )
        return await async_device_inventory(runtime)

    await _reply(connection, msg, update())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "rexense/pairing/status",
        probatio.Required("entry_id"): str,
    }
)
@websocket_api.async_response
async def websocket_pairing_status(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Read the remaining join window."""
    if (runtime := _runtime(hass, connection, msg)) is not None:
        await _reply(connection, msg, async_pairing_status(runtime))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        probatio.Required("type"): "rexense/pairing/set",
        probatio.Required("entry_id"): str,
        probatio.Required("mode"): probatio.In(PAIRING_MODES),
        probatio.Optional("duration", default=60): int,
        probatio.Optional("install_code", default=""): str,
        probatio.Optional("mac", default=""): str,
        probatio.Optional("mac_list", default=list): [str],
    }
)
@websocket_api.async_response
async def websocket_pairing_set(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Apply a validated, finite pairing window or explicitly stop pairing."""
    if (runtime := _runtime(hass, connection, msg)) is None:
        return
    try:
        params = pairing_parameters(
            msg["mode"],
            msg["duration"],
            msg["install_code"],
            msg["mac"],
            msg["mac_list"],
        )
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_format", str(err))
        return
    await _reply(connection, msg, async_set_pairing(runtime, params))


async def async_register_panel(hass: HomeAssistant) -> None:
    """Register shared routes once, using HA's native configuration-panel hook."""
    for handler in (
        websocket_gateways,
        websocket_subscribe_gateways,
        websocket_gateway,
        websocket_devices,
        websocket_device_remove,
        websocket_endpoint_update,
        websocket_topology,
        websocket_pairing_status,
        websocket_pairing_set,
    ):
        websocket_api.async_register_command(hass, handler)
    version = (await async_get_integration(hass, DOMAIN)).version
    static_url = f"/rexense_static/{version}"
    root = Path(__file__).parent
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                f"{static_url}/frontend", str(root / "frontend"), cache_headers=True
            ),
            StaticPathConfig(
                f"{static_url}/brand", str(root / "brand"), cache_headers=True
            ),
        ]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=DOMAIN,
        webcomponent_name="rexense-panel",
        sidebar_title="Rexense",
        sidebar_icon="mdi:zigbee",
        module_url=f"{static_url}/frontend/panel.js",
        config_panel_domain=DOMAIN,
        require_admin=True,
    )
