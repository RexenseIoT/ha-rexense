"""Exercise the sidebar panel through Home Assistant's HTTP and WebSocket APIs."""

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, call

import pytest
from aiorexense import RexenseAuthenticationError, RexenseConnectionError
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockUser,
    async_fire_time_changed,
)
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from homeassistant.components.frontend import DATA_PANELS
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import ADDRESS, GATEWAY_ID, MAC


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_reauth_notifies_open_panel(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A live entry can need reauthentication without changing its loaded state."""
    await setup(hass, mock_config_entry)
    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": "rexense/gateways/subscribe"})
    assert (await ws.receive_json())["success"]
    assert not (await ws.receive_json())["event"][0]["reauth_required"]
    mock_config_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    event = (await ws.receive_json())["event"][0]
    assert event["loaded"] and event["reauth_required"]
    (flow,) = mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})
    hass.config_entries.flow.async_abort(flow["flow_id"])
    assert not (await ws.receive_json())["event"][0]["reauth_required"]

    mock_gateway.async_start.side_effect = RexenseAuthenticationError
    assert not await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await ws.send_json_auto_id({"type": "rexense/gateways"})
    async with asyncio.timeout(5):
        while (message := await ws.receive_json())["type"] == "event":
            pass
    gateway = message["result"][0]
    assert gateway["state"] == "setup_error"
    assert gateway["reauth_required"]
    assert "api_key" not in gateway


async def test_offline_start_recovers_original_switch_and_notifies_open_panel(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep the panel open across HA's own retries, using a preexisting entity."""
    mock_config_entry.add_to_hass(hass)
    original = entity_registry.async_get_or_create(
        "switch",
        "rexense",
        f"{GATEWAY_ID}_{ADDRESS}_on",
        config_entry=mock_config_entry,
        suggested_object_id="original_relay",
    )
    mock_gateway.async_start.side_effect = [
        RexenseConnectionError(),
        RexenseConnectionError(),
        None,
    ]
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": "rexense/gateways/subscribe"})
    assert (await ws.receive_json())["success"]
    initial = (await ws.receive_json())["event"]
    assert [(g["entry_id"], g["state"]) for g in initial] == [
        (mock_config_entry.entry_id, "setup_retry")
    ]

    for expected in (ConfigEntryState.SETUP_RETRY, ConfigEntryState.LOADED):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=20))
        async with asyncio.timeout(10):
            while True:
                event = (await ws.receive_json())["event"]
                if any(
                    g["entry_id"] == mock_config_entry.entry_id
                    and g["state"] == expected.value
                    for g in event
                ):
                    break
        assert mock_config_entry.state is expected
    await hass.async_block_till_done()
    assert mock_gateway.async_start.await_count == 3
    assert hass.states.get(original.entity_id).state == "on"
    assert entity_registry.async_get(original.entity_id).id == original.id


async def test_sidebar_and_assets(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
) -> None:
    await setup(hass, mock_config_entry)
    panel = hass.data[DATA_PANELS]["rexense"]
    assert panel.sidebar_title == "Rexense"
    assert panel.config_panel_domain == "rexense"
    assert panel.require_admin
    assert panel.config["_panel_custom"]["name"] == "rexense-panel"
    client = await hass_client()
    module_url = panel.config["_panel_custom"]["module_url"]
    for filename in (
        "panel.js",
        "topology.js",
        "devices.js",
        "strings.js",
        "panel.css",
    ):
        asset = await client.get(module_url.rsplit("/", 1)[0] + "/" + filename)
        assert asset.status == 200
    assert (
        await client.get(module_url.rsplit("/frontend/", 1)[0] + "/brand/icon.png")
    ).status == 200

    ws = await hass_ws_client(hass)
    await ws.send_json_auto_id({"type": "rexense/gateways"})
    assert (await ws.receive_json())["result"] == [
        {
            "entry_id": mock_config_entry.entry_id,
            "title": "Rexense RG5100",
            "web_url": "http://192.0.2.1:8090",
            "loaded": True,
            "reauth_required": False,
            "state": "loaded",
        }
    ]
    await ws.send_json_auto_id(
        {"type": "rexense/devices", "entry_id": mock_config_entry.entry_id}
    )
    result = (await ws.receive_json())["result"]["devices"]
    assert len(result) == 1 and result[0]["mac"] == MAC
    assert result[0]["endpoints"][0]["sync_entity_id"] == "switch.tl0001_switch_1"
    assert result[0]["removable"]
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    assert hass.data[DATA_PANELS]["rexense"] is panel
    mock_gateway.client.async_request.assert_not_awaited()


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "rexense/gateways"},
        {"type": "rexense/gateways/subscribe"},
        {"type": "rexense/gateway", "entry_id": "protected"},
        {"type": "rexense/devices", "entry_id": "protected", "refresh": True},
        {
            "type": "rexense/device/remove",
            "entry_id": "protected",
            "mac": "1122334455667788",
        },
        {
            "type": "rexense/endpoint/update",
            "entry_id": "protected",
            "addr": ADDRESS,
            "lalias": "test",
        },
        {"type": "rexense/topology", "entry_id": "protected"},
        {"type": "rexense/pairing/status", "entry_id": "protected"},
        {"type": "rexense/pairing/set", "entry_id": "protected", "mode": "accept_all"},
    ],
)
async def test_management_requires_admin(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    payload: dict[str, Any],
) -> None:
    """An ordinary HA user cannot read network identifiers or open pairing."""
    await setup(hass, mock_config_entry)
    hass_admin_user.groups = []
    ws = await hass_ws_client(hass)
    mock_gateway.client.async_request.reset_mock()
    await ws.send_json_auto_id(payload)
    response = await ws.receive_json()
    assert response["success"] is False
    assert response["error"]["code"] == "unauthorized"
    mock_gateway.client.async_request.assert_not_awaited()


@pytest.mark.parametrize(
    ("domain", "error_code"), [("rexense", "not_ready"), ("demo", "not_found")]
)
async def test_unloaded_or_foreign_entry_rejected(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    domain: str,
    error_code: str,
) -> None:
    """Entry selection cannot reach another integration or an unloaded runtime."""
    await setup(hass, mock_config_entry)
    other = MockConfigEntry(domain=domain, data={"host": "other-host"})
    other.add_to_hass(hass)
    ws = await hass_ws_client(hass)
    mock_gateway.client.async_request.reset_mock()
    await ws.send_json_auto_id(
        {
            "type": "rexense/pairing/set",
            "entry_id": other.entry_id,
            "mode": "accept_all",
        }
    )
    response = await ws.receive_json()
    assert response["success"] is False
    assert response["error"]["code"] == error_code
    mock_gateway.client.async_request.assert_not_awaited()


async def test_pairing_command_and_status(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A frontend action reaches only the selected gateway with validated data."""
    await setup(hass, mock_config_entry)
    ws = await hass_ws_client(hass)
    mock_gateway.client.async_request.side_effect = [
        {"code": 0},
        {"code": 0, "type": "accept_all", "remaining": 120},
        {"code": 0},
        {"code": 0, "type": "idle", "remaining": 0},
    ]
    await ws.send_json_auto_id(
        {
            "type": "rexense/pairing/set",
            "entry_id": mock_config_entry.entry_id,
            "mode": "accept_all",
            "duration": 120,
        }
    )
    response = await ws.receive_json()
    assert response["success"] is True
    assert response["result"] == {
        "active": True,
        "remaining": 120,
        "mode": "accept_all",
    }
    await ws.send_json_auto_id(
        {
            "type": "rexense/pairing/set",
            "entry_id": mock_config_entry.entry_id,
            "mode": "idle",
        }
    )
    response = await ws.receive_json()
    assert response["result"]["active"] is False
    assert mock_gateway.client.async_request.await_args_list == [
        call("gateway.permit_join.set", {"type": "accept_all", "duration": 120}),
        call("gateway.permit_join.get", None),
        call("gateway.permit_join.set", {"type": "idle"}),
        call("gateway.permit_join.get", None),
    ]


@pytest.mark.parametrize(
    "data",
    [
        {"mode": "accept_all", "duration": 0},
        {"mode": "install_code", "install_code": "invalid"},
        {"mode": "white_list", "mac_list": []},
    ],
)
async def test_invalid_pairing_never_reaches_gateway(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    data: dict[str, Any],
) -> None:
    """Schema and domain validation happen before sending a radio-management RPC."""
    await setup(hass, mock_config_entry)
    ws = await hass_ws_client(hass)
    mock_gateway.client.async_request.reset_mock()
    await ws.send_json_auto_id(
        {"type": "rexense/pairing/set", "entry_id": mock_config_entry.entry_id, **data}
    )
    response = await ws.receive_json()
    assert response["error"]["code"] == "invalid_format"
    mock_gateway.client.async_request.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (RexenseConnectionError("offline"), "cannot_connect"),
        (RexenseAuthenticationError("invalid key"), "auth_failed"),
    ],
)
async def test_management_error_is_reported_without_retry(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    error: Exception,
    code: str,
) -> None:
    """A failed management command is not silently replayed."""
    await setup(hass, mock_config_entry)
    ws = await hass_ws_client(hass)
    mock_gateway.client.async_request.reset_mock()
    mock_gateway.client.async_request.side_effect = error
    await ws.send_json_auto_id(
        {
            "type": "rexense/pairing/set",
            "entry_id": mock_config_entry.entry_id,
            "mode": "idle",
        }
    )
    response = await ws.receive_json()
    assert response["error"]["code"] == code
    mock_gateway.client.async_request.assert_awaited_once_with(
        "gateway.permit_join.set", {"type": "idle"}
    )
    await hass.async_block_till_done()
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})) is (
        code == "auth_failed"
    )


async def test_removed_entry_fails_cleanly(
    hass: HomeAssistant,
    mock_gateway: MagicMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """An open panel cannot use a stale connection after entry unload."""
    await setup(hass, mock_config_entry)
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    ws = await hass_ws_client(hass)
    mock_gateway.client.async_request.reset_mock()
    await ws.send_json_auto_id(
        {"type": "rexense/topology", "entry_id": mock_config_entry.entry_id}
    )
    response = await ws.receive_json()
    assert response["error"]["code"] == "not_ready"
    mock_gateway.client.async_request.assert_not_awaited()
