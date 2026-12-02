"""Gateway management operations and allowlisted data for the HA interface."""

import re
from collections import defaultdict
from collections.abc import Iterable
from math import isfinite
from typing import Any

from aiorexense import (
    RexenseConnectionError,
    RexenseError,
    gateway_identity,
    validate_gateway,
)
from yarl import URL

from homeassistant.const import CONF_HOST
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .runtime import RexenseConfigEntry, RexenseData

PAIRING_MODES = ("accept_all", "install_code", "install_code_mac", "white_list", "idle")
MAX_PAIRING_SECONDS = 3600
MAX_TOPOLOGY_CHAINS = 5000


def gateway_web_url(entry: RexenseConfigEntry) -> str:
    """Link to the gateway's HTTP management listener, independently of WS TLS."""
    return str(URL.build(scheme="http", host=entry.data[CONF_HOST], port=8090))


def _fields(source: Any, keys: Iterable[str]) -> dict[str, Any]:
    """Copy only scalar fields so nested credentials cannot reach the UI."""
    if not isinstance(source, dict):
        return {}
    return {
        key: value
        for key in keys
        if (value := source.get(key)) is not None
        and isinstance(value, (str, int, float, bool))
        and (not isinstance(value, float) or isfinite(value))
    }


def gateway_summary(runtime: RexenseData) -> dict[str, Any]:
    """Expose basic information, excluding cloud credentials and network keys."""
    entry = runtime.entry
    info = runtime.gateway.gateway
    system = info.get("system", {})
    devices: dict[str, dict[str, Any]] = {}
    registry = dr.async_get(runtime.hass)
    for mac, node in runtime.gateway.nodes.items():
        device = registry.async_get_device_by_identifier(
            (DOMAIN, f"{entry.unique_id}_{mac}"), entry.entry_id
        )
        devices.setdefault(
            mac,
            {
                "mac": mac,
                "name": (device.name_by_user or device.name)
                if device
                else node.get("model_id") or mac,
                "model": node.get("model_id"),
                "state": node.get("state", "unknown"),
                "device_id": device.id if device else None,
            },
        )
    return {
        "entry_id": entry.entry_id,
        "title": entry.title,
        "host": entry.data[CONF_HOST],
        "web_url": gateway_web_url(entry),
        "device_id": runtime.gateway_device_id,
        "connected": runtime.gateway.connected,
        "taxonomy_version": info.get("taxonomy_version"),
        "updated_at": runtime.gateway_updated_at.isoformat(),
        "system": {
            **_fields(
                system,
                ("model", "sn", "hw_version", "sw_version", "uptime", "app_uptime"),
            ),
            "memory": _fields(system.get("memory"), ("total_kb", "free_kb")),
            "time": _fields(
                system.get("time"), ("utc_ts", "utc_offset", "timezone", "dst")
            ),
        },
        "network": {
            interface: _fields(
                info.get("network", {}).get(interface),
                (
                    "mac",
                    "ip",
                    "mask",
                    "gateway",
                    "dns",
                    "link",
                    "connected",
                    "ssid",
                    "rssi",
                    "enable",
                    "clients",
                ),
            )
            for interface in ("eth", "sta", "ap")
        },
        "zigbee": _fields(
            info.get("mesh", {}).get("zigbee"),
            (
                "nwk_state",
                "mac",
                "node_type",
                "node_id",
                "pan_id",
                "ext_pan_id",
                "channel",
                "tx_power",
                "secure_mode",
            ),
        ),
        "rcp": _fields(
            info.get("rcp", {}).get("zigbee"),
            ("mac", "uni", "fw_name", "version", "datecode"),
        ),
        "devices": list(devices.values()),
        "device_count": len(devices),
        "endpoint_count": len(runtime.gateway.endpoints),
    }


async def async_refresh_gateway(runtime: RexenseData) -> dict[str, Any]:
    """Refresh requested information without replacing the authenticated client."""
    info = await runtime.async_request("gateway.info.get")
    validate_gateway(info)
    entry = runtime.entry
    if gateway_identity(info) != entry.unique_id:
        raise RexenseError("The address belongs to a different gateway")
    runtime.gateway.gateway = info
    runtime.gateway_updated_at = dt_util.utcnow()
    if runtime.gateway_device_id:
        system = info.get("system", {})
        dr.async_get(runtime.hass).async_update_device(
            runtime.gateway_device_id,
            model=system.get("model"),
            sw_version=system.get("sw_version"),
            hw_version=system.get("hw_version"),
            serial_number=system.get("sn"),
            configuration_url=gateway_web_url(entry),
        )
    return gateway_summary(runtime)


def device_inventory(runtime: RexenseData) -> dict[str, Any]:
    """List every reported physical device, including devices without HA entities."""
    entry = runtime.entry
    devices = gateway_summary(runtime)["devices"]
    device_registry = dr.async_get(runtime.hass)
    area_registry = ar.async_get(runtime.hass)
    entities: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entity in er.async_entries_for_config_entry(
        er.async_get(runtime.hass), entry.entry_id
    ):
        if entity.device_id is not None:
            entities[entity.device_id].append(
                {
                    "entity_id": entity.entity_id,
                    "name": entity.name or entity.original_name or entity.entity_id,
                    "disabled": entity.disabled_by is not None,
                }
            )
    endpoints: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for endpoint in runtime.gateway.endpoints.values():
        sync = runtime.metadata_sync
        linked = sync.entity_for_endpoint(endpoint.addr)
        endpoints[endpoint.mac].append(
            {
                "address": endpoint.addr,
                "type": endpoint.dev_type,
                "state": endpoint.state,
                "domains": sorted(endpoint.definitions),
                "sync_entity_id": linked.entity_id if linked else None,
                "sync_pending": sync.pending(endpoint.addr),
                "sync_error": endpoint.addr in sync.errors,
                **_fields(endpoint.metadata, ("lalias", "larea")),
            }
        )
    for device in devices:
        node = runtime.gateway.nodes[device["mac"]]
        registered = (
            device_registry.async_get(device["device_id"])
            if device["device_id"]
            else None
        )
        area = (
            area_registry.async_get_area(registered.area_id)
            if registered is not None and registered.area_id
            else None
        )
        device.update(
            **_fields(
                node,
                (
                    "mfg_name",
                    "sw_build_id",
                    "model_id",
                    "node_type",
                    "protocol",
                ),
            ),
            **{
                key: value
                for key, low, high in (
                    ("rssi", -128, 127),
                    ("lqi", 0, 255),
                    ("node_id", 0, 65535),
                    ("mfg_code", 0, 65535),
                    ("last_comm_time", 1, 253402300799),
                    ("offline_interval_s", 0, 4294967295),
                )
                if isinstance(value := node.get(key), (int, float))
                and not isinstance(value, bool)
                and isfinite(value)
                and low <= value <= high
            },
            ha_received_at=node.get("received_at"),
            area=area.name if area else None,
            endpoints=endpoints[device["mac"]],
            entities=entities.get(device["device_id"], []),
            removable=removable_device(runtime, device["mac"]),
        )
    return {
        "devices": devices,
        "connected": runtime.gateway.connected,
        "updated_at": dt_util.utcnow().isoformat(),
    }


async def async_device_inventory(
    runtime: RexenseData, *, refresh: bool = False
) -> dict[str, Any]:
    """Refresh the device snapshot only when explicitly requested."""
    if refresh:
        await runtime.async_refresh_inventory()
    return device_inventory(runtime)


def removable_device(runtime: RexenseData, mac: str) -> bool:
    """Allow only known physical children of this gateway."""
    mac = _node_id(mac)
    if (
        not re.fullmatch(r"[0-9A-F]{16}", mac)
        or mac in ("0" * 16, "F" * 16)
        or (node := runtime.gateway.nodes.get(mac)) is None
        or node.get("node_type", node.get("type")) in ("coordinator", "orchestrator")
    ):
        return False
    gateway = runtime.gateway.gateway
    return mac not in {
        _node_id(str(value))
        for value in (
            gateway.get("mesh", {}).get("zigbee", {}).get("mac"),
            gateway.get("rcp", {}).get("zigbee", {}).get("mac"),
            gateway.get("system", {}).get("sn"),
        )
        if value
    }


async def async_remove_device(runtime: RexenseData, mac: str) -> dict[str, Any]:
    """Remove once, then distinguish accepted removal from confirmed absence."""
    mac = _node_id(mac)
    if not removable_device(runtime, mac):
        raise RexenseError("Device is not a removable child of this gateway")
    if mac in runtime.removing_devices:
        raise RexenseError("Device removal is already in progress")
    if not runtime.gateway.connected:
        raise RexenseConnectionError("Gateway is disconnected")
    runtime.removing_devices.add(mac)
    try:
        await runtime.async_request("device.remove", {"mac": mac})
        refresh_failed = False
        try:
            await runtime.async_refresh_inventory()
        except RexenseError:
            refresh_failed = True
        return {
            "status": "accepted" if mac in runtime.gateway.nodes else "removed",
            "refresh_failed": refresh_failed,
            "inventory": device_inventory(runtime),
        }
    finally:
        runtime.removing_devices.discard(mac)


def pairing_parameters(
    mode: str,
    duration: int = 60,
    install_code: str = "",
    mac: str = "",
    mac_list: list[str] | None = None,
) -> dict[str, Any]:
    """Validate the concrete pairing modes from the gateway protocol."""
    if mode not in PAIRING_MODES:
        raise ValueError("Unsupported pairing mode")
    if mode == "idle":
        return {"type": "idle"}
    if (
        isinstance(duration, bool)
        or not isinstance(duration, int)
        or not 1 <= duration <= MAX_PAIRING_SECONDS
    ):
        raise ValueError("Pairing duration must be between 1 and 3600 seconds")
    params: dict[str, Any] = {"type": mode, "duration": duration}
    if mode in ("install_code", "install_code_mac"):
        code = install_code.strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}", code):
            raise ValueError("Install code must contain 32 hexadecimal characters")
        params["config"] = {"install_code": code.upper()}
    if mode == "install_code_mac":
        params["config"]["mac"] = _pairing_mac(mac)
    if mode == "white_list":
        if not mac_list or len(mac_list) > 100:
            raise ValueError("Provide between 1 and 100 whitelist addresses")
        addresses = list(dict.fromkeys(_pairing_mac(value) for value in mac_list))
        params["config"] = {"total": len(addresses), "offset": 0, "mac_list": addresses}
    return params


def _pairing_mac(value: str) -> str:
    """Normalize an IEEE address without accepting arbitrary identifiers."""
    value = value.strip().replace(":", "").replace("-", "").upper()
    if not re.fullmatch(r"[0-9A-F]{16}", value):
        raise ValueError("Device address must contain 16 hexadecimal characters")
    return value


async def async_pairing_status(runtime: RexenseData) -> dict[str, Any]:
    """Read the actual remaining join window from the gateway."""
    result = await runtime.async_request("gateway.permit_join.get")
    remaining = result.get("remaining")
    mode = result.get("type")
    if (
        not isinstance(mode, str)
        or isinstance(remaining, bool)
        or not isinstance(remaining, int)
        or remaining < 0
    ):
        raise RexenseError("Invalid gateway pairing status")
    return {
        "mode": mode,
        "remaining": remaining,
        "active": mode != "idle" and remaining > 0,
    }


async def async_set_pairing(
    runtime: RexenseData, params: dict[str, Any]
) -> dict[str, Any]:
    """Send one pairing change; a timeout must never replay the command."""
    await runtime.async_request("gateway.permit_join.set", params)
    return await async_pairing_status(runtime)


def _node_id(value: str) -> str:
    """Match device addresses while retaining synthetic COO/O11N identifiers."""
    normalized = value.strip().upper()
    compact = normalized.replace(":", "").replace("-", "")
    return compact if re.fullmatch(r"[0-9A-F]{16}", compact) else normalized


def topology_graph(
    chains: list[dict[str, Any]],
    devices: list[dict[str, Any]],
    gateway: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Project reported chains into unique nodes and directed links."""
    metadata = {_node_id(device["mac"]): device for device in devices}
    nodes: dict[str, dict[str, Any]] = {}
    links: dict[tuple[str, str], dict[str, Any]] = {}
    chain_roots: set[str] = set()
    for chain in chains:
        previous: str | None = None
        for index, raw in enumerate(chain.get("nodes", [])):
            if (
                not isinstance(raw, dict)
                or not isinstance(raw.get("mac"), str)
                or not raw["mac"].strip()
            ):
                previous = None
                continue
            node_id = _node_id(raw["mac"])
            if index == 0:
                chain_roots.add(node_id)
            meta = metadata.get(node_id, {})
            model = raw.get("model_id") or meta.get("model")
            role = str(raw.get("type", "unknown")).lower()
            if node_id == "O11N":
                role = "orchestrator"
            elif node_id == "COO" or node_id.startswith("COO:"):
                role = "coordinator"
            elif str(model).upper() == "REX-RCP-HOST":
                role = "aggregator"
            elif role in ("ed", "end_device"):
                role = "sed" if raw.get("sleepy") is True else "ed"
            if role not in (
                "orchestrator",
                "coordinator",
                "aggregator",
                "router",
                "ed",
                "sed",
            ):
                role = "unknown"
            node = {
                "id": node_id,
                "name": meta.get("name") or node_id,
                "model": model,
                "type": role,
                "state": meta.get("state", "unknown"),
                "device_id": meta.get("device_id"),
                **_fields(raw, ("lqi", "in_cost", "out_cost", "timeout")),
            }
            nodes.setdefault(node_id, node)
            if previous is not None and previous != node_id:
                links.setdefault(
                    (previous, node_id),
                    {
                        "source": previous,
                        "target": node_id,
                        **_fields(raw, ("lqi", "in_cost", "out_cost")),
                    },
                )
            previous = node_id
    if gateway is not None:
        radio = gateway["zigbee"].get("mac") or gateway["rcp"].get("mac")
        radio_id = _node_id(radio) if isinstance(radio, str) and radio else None
        serial = gateway["system"].get("sn")
        aliases = [radio_id, f"COO:{serial}".upper(), "O11N", "COO"]
        gateway_id = next(
            (alias for alias in aliases if alias in nodes), radio_id or "COO"
        )
        gateway_node = nodes.setdefault(gateway_id, {"id": gateway_id})
        gateway_node.update(
            name=gateway["title"],
            model=gateway["system"].get("model"),
            type="orchestrator" if gateway_id == "O11N" else "coordinator",
            state="online" if gateway["connected"] else "offline",
            device_id=gateway["device_id"],
            is_gateway=True,
        )
        children = {target for _, target in links}
        for root in sorted(chain_roots - children - {gateway_id}):
            if not re.fullmatch(r"[0-9A-F]{16}", root) or nodes[root]["type"] in (
                "coordinator",
                "orchestrator",
            ):
                continue
            # Some gateways omit the coordinator; this is membership, not a route.
            links[gateway_id, root] = {
                "source": gateway_id,
                "target": root,
                "kind": "membership",
            }
    for link in links.values():
        if link.get("kind") == "membership":
            continue
        roles = {nodes[link["source"]]["type"], nodes[link["target"]]["type"]}
        link["kind"] = (
            "ethernet" if roles == {"coordinator", "aggregator"} else "wireless"
        )
    return {
        "nodes": list(nodes.values()),
        "links": list(links.values()),
        "chain_count": len(chains),
    }


async def async_topology(runtime: RexenseData) -> dict[str, Any]:
    """Read all topology pages, rejecting broken pagination instead of looping."""
    chains: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        params: dict[str, Any] = {"limit": 200}
        if cursor is not None:
            params["cursor"] = cursor
        result = await runtime.async_request("device.topo", params)
        items = result.get("items")
        if not isinstance(items, list) or not all(
            isinstance(item, dict) and isinstance(item.get("nodes"), list)
            for item in items
        ):
            raise RexenseError("Invalid topology response")
        chains.extend(items)
        if len(chains) > MAX_TOPOLOGY_CHAINS or len(seen) >= 100:
            raise RexenseError("Topology response exceeds the supported size")
        paging = result.get("paging", {})
        if not paging.get("has_more"):
            break
        cursor = paging.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise RexenseError("Gateway returned a repeated or empty topology cursor")
        seen.add(cursor)
    gateway = gateway_summary(runtime)
    graph = topology_graph(chains, gateway["devices"], gateway)
    graph["updated_at"] = dt_util.utcnow().isoformat()
    return graph
