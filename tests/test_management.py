"""Validate the management panel's gateway inputs and topology projection."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.rexense.management import (
    gateway_web_url,
    pairing_parameters,
    topology_graph,
)

from .conftest import MAC


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        (
            {"mode": "accept_all", "duration": 60},
            {"type": "accept_all", "duration": 60},
        ),
        ({"mode": "idle"}, {"type": "idle"}),
        (
            {"mode": "install_code", "install_code": "a" * 32},
            {
                "type": "install_code",
                "duration": 60,
                "config": {"install_code": "A" * 32},
            },
        ),
        (
            {"mode": "install_code_mac", "install_code": "a" * 32, "mac": MAC},
            {
                "type": "install_code_mac",
                "duration": 60,
                "config": {"install_code": "A" * 32, "mac": MAC},
            },
        ),
        (
            {"mode": "white_list", "mac_list": [MAC, MAC]},
            {
                "type": "white_list",
                "duration": 60,
                "config": {"total": 1, "offset": 0, "mac_list": [MAC]},
            },
        ),
    ],
)
def test_pairing_payload(params: dict[str, Any], expected: dict[str, Any]) -> None:
    """Translate supported pairing choices to the exact gateway wire contract."""
    assert pairing_parameters(**params) == expected


@pytest.mark.parametrize(
    "params",
    [
        {"mode": "network_reset"},
        {"mode": "accept_all", "duration": 0},
        {"mode": "accept_all", "duration": 3601},
        {"mode": "accept_all", "duration": True},
        {"mode": "install_code", "install_code": "invalid"},
        {"mode": "install_code_mac", "install_code": "a" * 32, "mac": "invalid"},
        {"mode": "white_list", "mac_list": []},
        {"mode": "white_list", "mac_list": [MAC] * 101},
    ],
)
def test_pairing_rejects_invalid_input(params: dict[str, Any]) -> None:
    """Reject invalid input before it reaches the network."""
    with pytest.raises(ValueError):
        pairing_parameters(**params)


def test_gateway_web_url_ipv6() -> None:
    """Keep the requested HTTP port separate from the WebSocket endpoint."""
    entry = MockConfigEntry(
        domain="rexense", data={"host": "2001:db8::1", "port": 443, "ssl": True}
    )
    assert gateway_web_url(entry) == "http://[2001:db8::1]:8090"


def test_topology_preserves_reported_links_and_metadata() -> None:
    """Merge repeated chains while retaining real link metrics and device links."""
    chains = [
        {
            "nodes": [
                {"mac": "COO"},
                {"mac": MAC, "type": "router", "lqi": 0, "in_cost": 7},
            ]
        },
        {
            "nodes": [
                {"mac": "COO"},
                {"mac": MAC, "type": "router", "lqi": 0, "in_cost": 7},
                {
                    "mac": "AABBCCDDEEFF0011",
                    "type": "end_device",
                    "sleepy": True,
                    "lqi": 220,
                },
            ]
        },
        {"nodes": [{"mac": "LOST", "type": "unknown"}]},
    ]
    graph = topology_graph(
        chains,
        [
            {
                "mac": MAC,
                "name": "Desk",
                "model": "Lamp",
                "device_id": "device-id",
                "state": "online",
            }
        ],
    )
    assert len(graph["nodes"]) == 4
    assert len(graph["links"]) == 2
    assert graph["links"][0] == {
        "source": "COO",
        "target": MAC,
        "lqi": 0,
        "in_cost": 7,
        "kind": "wireless",
    }
    assert graph["nodes"][1]["name"] == "Desk"
    assert graph["nodes"][1]["device_id"] == "device-id"
    assert graph["nodes"][2]["type"] == "sed"
    assert all(link["target"] != "LOST" for link in graph["links"])
