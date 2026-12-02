"""Test operations shared by the gateway panel and Home Assistant registries."""

from copy import deepcopy
from unittest.mock import MagicMock, call

import pytest
from aiorexense import RexenseConnectionError, RexenseError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.rexense import management
from custom_components.rexense.runtime import RexenseData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er

from .conftest import ADDRESS, INFO, MAC, notify_gateway


@pytest.fixture
async def runtime(
    hass: HomeAssistant, mock_gateway: MagicMock, mock_config_entry: MockConfigEntry
) -> RexenseData:
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry.runtime_data


async def test_gateway_refresh(runtime: RexenseData, mock_gateway: MagicMock) -> None:
    info = {
        **INFO,
        "network": {"sta": {"ssid": "test", "password": "sensitive"}},
        "mesh": {"zigbee": {"channel": 20, "network_key": "sensitive"}},
    }
    mock_gateway.client.async_request.return_value = info
    view = await management.async_refresh_gateway(runtime)
    assert view["network"]["sta"] == {"ssid": "test"}
    assert view["zigbee"] == {"channel": 20}
    mock_gateway.client.async_request.return_value = {
        **info,
        "system": {"sn": "another-gateway"},
    }
    with pytest.raises(RexenseError, match="different gateway"):
        await management.async_refresh_gateway(runtime)
    assert mock_gateway.gateway == info


async def test_topology_and_inventory(
    runtime: RexenseData, mock_gateway: MagicMock
) -> None:
    mock_gateway.nodes["00124B0000000002"] = {"model_id": "Router", "state": "offline"}
    inventory = management.device_inventory(runtime)["devices"]
    router = next(d for d in inventory if d["model"] == "Router")
    assert router["entities"] == [] and router["endpoints"] == []
    pages = [
        {
            "items": [{"nodes": [{"mac": MAC, "type": "ed"}]}],
            "paging": {"has_more": True, "next_cursor": "next"},
        },
        {"items": [], "paging": {}},
    ]
    mock_gateway.client.async_request.side_effect = pages
    graph = await management.async_topology(runtime)
    assert any(n.get("is_gateway") for n in graph["nodes"])
    assert any(
        link["kind"] == "membership" and link["target"] == MAC
        for link in graph["links"]
    )
    assert mock_gateway.client.async_request.await_args_list == [
        call("device.topo", {"limit": 200}),
        call("device.topo", {"limit": 200, "cursor": "next"}),
    ]
    mock_gateway.client.async_request.side_effect = [pages[0], pages[0]]
    with pytest.raises(RexenseError, match="cursor"):
        await management.async_topology(runtime)


async def test_safe_removal(runtime: RexenseData, mock_gateway: MagicMock) -> None:
    rpc = mock_gateway.client.async_request
    mock_gateway.gateway["mesh"] = {"zigbee": {"mac": MAC}}
    with pytest.raises(RexenseError, match="removable"):
        await management.async_remove_device(runtime, MAC)
    rpc.assert_not_awaited()
    del mock_gateway.gateway["mesh"]
    assert (await management.async_remove_device(runtime, MAC))["status"] == "accepted"
    rpc.assert_awaited_once_with("device.remove", {"mac": MAC})
    mock_gateway.async_refresh_inventory.side_effect = lambda: (
        mock_gateway.nodes.clear()
    )
    assert (await management.async_remove_device(runtime, MAC))["status"] == "removed"
    assert not runtime.removing_devices
    mock_gateway.connected = False
    with pytest.raises(RexenseConnectionError):
        await management.async_set_pairing(runtime, {"type": "idle"})
    assert rpc.await_count == 2


async def test_endpoint_edit_and_feedback(
    runtime: RexenseData,
    mock_gateway: MagicMock,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    endpoint = mock_gateway.endpoints[ADDRESS]
    reported = {"endpoint": 1, "lalias": "Desk", "larea": "Office"}
    endpoint.metadata.update(reported)
    notify_gateway(mock_gateway)
    await hass.async_block_till_done()
    eid = "switch.tl0001_switch_1"
    assert entity_registry.async_get(eid).name == "Desk"
    assert (
        entity_registry.async_get(eid).area_id
        == area_registry.async_get_area_by_name("Office").id
    )
    rpc = mock_gateway.client.async_request
    rpc.assert_not_awaited()

    def handle(method, params):
        assert params["addr"] == ADDRESS
        if method == "device.logic.get":
            return {"code": 0, "mac": MAC, "endpoint": reported.copy()}
        assert method == "device.logic.set"
        reported.update(lalias=params["lalias"], larea=params["larea"])
        return {"code": 0}

    rpc.side_effect = handle
    await runtime.metadata_sync.async_set(ADDRESS, {"lalias": "Reading light"})
    await hass.async_block_till_done()
    assert entity_registry.async_get(eid).name == "Reading light"
    assert reported["larea"] == "Office" and rpc.await_count == 3
    entity_registry.async_update_entity(eid, name="HA rename")
    await hass.async_block_till_done()
    assert reported["lalias"] == "HA rename"
    assert rpc.await_count == 6


async def test_newly_paired_switch(
    runtime: RexenseData, mock_gateway: MagicMock, hass: HomeAssistant
) -> None:
    new = deepcopy(mock_gateway.endpoints[ADDRESS])
    new.addr = f"{MAC}:2"
    mock_gateway.endpoints[new.addr] = new
    notify_gateway(mock_gateway)
    notify_gateway(mock_gateway)
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids("switch")) == 2
    assert hass.states.get("switch.tl0001_switch_2").state == "on"
