"""Synchronize logical endpoint names and areas with Home Assistant registries."""

import asyncio
import logging
from collections import defaultdict
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from aiorexense import (
    RexenseConnectionError,
    RexenseError,
)
from aiorexense.models import canonical_addr

from homeassistant.core import Event, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN

if TYPE_CHECKING:
    from .runtime import RexenseData

_LOGGER = logging.getLogger(__name__)


class EndpointMetadataSync:
    """Keep endpoint metadata independent of the physical device's HA settings."""

    def __init__(self, runtime: "RexenseData") -> None:
        """Initialize per-entry state; no registry edits trigger initial writes."""
        self.runtime = runtime
        self.hass = runtime.hass
        self.registry = er.async_get(self.hass)
        self.areas = ar.async_get(self.hass)
        self.errors: dict[str, str] = {}
        self._seen: dict[str, tuple[str | None, str | None]] = {}
        self._applied: dict[str, tuple[Any, ...]] = {}
        self._pending: dict[str, dict[str, str]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._stopping = False

    @callback
    def async_start(self) -> None:
        """Listen after platforms have registered their initial entities."""
        entry = self.runtime.entry
        entry.async_on_unload(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._entity_changed
            )
        )
        entry.async_on_unload(
            self.hass.bus.async_listen(
                ar.EVENT_AREA_REGISTRY_UPDATED, self._area_changed
            )
        )
        entry.async_on_unload(self.runtime.gateway.subscribe(self.async_reconcile))
        self.async_reconcile()

    def entity_for_endpoint(self, addr: str) -> er.RegistryEntry | None:
        """Return the switch owned by this entry at the logical address."""
        entry = self.runtime.entry
        entity_id = self.registry.async_get_entity_id(
            "switch", DOMAIN, f"{entry.unique_id}_{addr}_on"
        )
        entity = self.registry.async_get(entity_id) if entity_id else None
        return entity if entity and entity.config_entry_id == entry.entry_id else None

    def pending(self, addr: str) -> bool:
        """Indicate work that has not yet been confirmed by the gateway."""
        return addr in self._pending or self._locks[addr].locked()

    @callback
    def async_reconcile(self, *, refresh: bool = False) -> None:
        """Import reported values without echoing registry edits to the gateway."""
        if self._stopping or not self.runtime.gateway.connected:
            return
        for addr, endpoint in self.runtime.gateway.endpoints.items():
            if self.pending(addr) or (addr in self.errors and not refresh):
                continue
            entity = self.entity_for_endpoint(addr)
            if entity is None:
                continue
            meta = endpoint.metadata
            alias = (meta.get("lalias") or "") if "lalias" in meta else None
            area_name = (meta.get("larea") or "") if "larea" in meta else None
            signature = (alias, area_name, entity.entity_id)
            if not refresh and self._applied.get(addr) == signature:
                continue
            self._applied[addr] = signature
            self.errors.pop(addr, None)
            changes: dict[str, Any] = {}
            if isinstance(alias, str):
                changes["name"] = alias or None
                changes["original_name"] = alias or f"Switch {addr.rsplit(':', 1)[1]}"
            if isinstance(area_name, str):
                area = (
                    self.areas.async_get_area_by_name(area_name) if area_name else None
                )
                if area is None and area_name:
                    area = self.areas.async_create(area_name)
                changes["area_id"] = area.id if area else None
            if changes:
                # HA can dispatch its registry event before async_update_entity returns.
                self._seen[entity.entity_id] = (
                    changes.get("name", entity.name),
                    changes.get("area_id", entity.area_id),
                )
                entity = self.registry.async_update_entity(entity.entity_id, **changes)
            self._seen[entity.entity_id] = (entity.name, entity.area_id)

    @callback
    def _entity_changed(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Send explicit name/area edits, ignoring our own already-seen values."""
        if self._stopping:
            return
        if event.data["action"] not in ("create", "update"):
            return
        entity = self.registry.async_get(event.data["entity_id"])
        entry = self.runtime.entry
        if (
            entity is None
            or entity.config_entry_id != entry.entry_id
            or entity.platform != DOMAIN
        ):
            return
        if event.data["action"] == "create":
            self.async_reconcile()
            return
        old_id = event.data.get("old_entity_id", entity.entity_id)
        previous = self._seen.pop(old_id, (entity.name, entity.area_id))
        current = (entity.name, entity.area_id)
        self._seen[entity.entity_id] = current
        if previous == current:
            return
        addr = entity.unique_id.removeprefix(f"{entry.unique_id}_").removesuffix("_on")
        if (
            addr not in self.runtime.gateway.endpoints
            or entity != self.entity_for_endpoint(addr)
        ):
            return
        changes: dict[str, str] = {}
        if previous[0] != current[0]:
            changes["lalias"] = entity.name or ""
        if previous[1] != current[1]:
            area = self.areas.async_get_area(entity.area_id) if entity.area_id else None
            changes["larea"] = area.name if area else ""
        if changes:
            self._queue(addr, changes)

    @callback
    def _area_changed(self, event: Event[ar.EventAreaRegistryUpdatedData]) -> None:
        """A renamed HA area changes the name stored by each assigned endpoint."""
        if self._stopping or event.data["action"] != "update":
            return
        if (area_id := event.data["area_id"]) is None:
            return
        area = self.areas.async_get_area(area_id)
        if area is None:
            return
        for addr, endpoint in self.runtime.gateway.endpoints.items():
            if (
                (entity := self.entity_for_endpoint(addr)) is not None
                and entity.area_id == area.id
                and endpoint.metadata.get("larea") != area.name
            ):
                self._queue(addr, {"larea": area.name})

    @callback
    def _queue(self, addr: str, changes: dict[str, str]) -> None:
        """Coalesce adjacent edits while retaining independent endpoint values."""
        self._pending.setdefault(addr, {}).update(changes)
        if addr in self._tasks:
            return
        entry = self.runtime.entry
        self._tasks[addr] = entry.async_create_task(
            self.hass, self._send_pending(addr), "rexense endpoint metadata"
        )

    async def _send_pending(self, addr: str) -> None:
        """Send each user change once; failures require an explicit new edit."""
        try:
            while addr in self._pending and not self._stopping:
                await asyncio.sleep(0.15)
                changes = self._pending.pop(addr)
                try:
                    await self.async_set(addr, changes)
                except RexenseError:
                    _LOGGER.warning(
                        "Could not synchronize Rexense endpoint metadata; refresh device details to confirm"
                    )
        finally:
            self._tasks.pop(addr, None)

    async def async_set(self, addr: str, changes: dict[str, str]) -> None:
        """Write a known endpoint and confirm its metadata with a separate read."""
        addr = canonical_addr(addr)
        if (
            addr not in self.runtime.gateway.endpoints
            or not changes
            or set(changes) - {"lalias", "larea"}
        ):
            raise RexenseError("Unknown endpoint or invalid metadata")
        if any(
            not isinstance(value, str) or len(value) > 255 for value in changes.values()
        ):
            self.errors[addr] = "Names and areas must contain at most 255 characters"
            raise RexenseError("Names and areas must contain at most 255 characters")
        try:
            await self._write(addr, changes)
        except RexenseError:
            self.errors[addr] = (
                "Synchronization failed; refresh to confirm the gateway values"
            )
            raise
        else:
            self.errors.pop(addr, None)
            self._applied.pop(addr, None)
            self.async_reconcile()

    async def _write(self, addr: str, changes: dict[str, str]) -> None:
        """Serialize metadata writes with inventory refreshes and verify the result."""
        async with self._locks[addr], self.runtime.gateway.inventory_lock:
            if self._stopping or not self.runtime.gateway.connected:
                raise RexenseConnectionError("Gateway is disconnected")
            endpoint = self.runtime.gateway.endpoints.get(addr)
            if endpoint is None:
                raise RexenseError("Endpoint is no longer available")
            # Read first so an HA edit cannot overwrite a newer unrelated field.
            before = await self._read(addr)
            if self._stopping:
                raise RexenseConnectionError("Integration is stopping")
            values = {key: before[key] for key in ("lalias", "larea")}
            values.update(changes)
            await self.runtime.async_request(
                "device.logic.set", {"addr": addr, **values}
            )
            confirmed = await self._read(addr)
            endpoint.metadata.update(confirmed)
            if any(confirmed[key] != value for key, value in values.items()):
                raise RexenseError(
                    "Gateway did not confirm the requested name and area; refresh to check"
                )

    async def _read(self, addr: str) -> dict[str, str]:
        """Accept the protocol's single-endpoint and legacy array responses."""
        result = await self.runtime.async_request("device.logic.get", {"addr": addr})
        mac, number = addr.split(":")
        if str(result.get("mac", "")).upper() != mac:
            raise RexenseError("Gateway returned metadata for a different device")
        candidates = (
            [result["endpoint"]]
            if isinstance(result.get("endpoint"), dict)
            else result.get("endpoints", [])
        )
        for endpoint in candidates if isinstance(candidates, list) else []:
            if (
                isinstance(endpoint, dict)
                and str(endpoint.get("endpoint")) == number
                and all(
                    key in endpoint and isinstance(endpoint[key], (str, type(None)))
                    for key in ("lalias", "larea")
                )
            ):
                return {key: endpoint[key] or "" for key in ("lalias", "larea")}
        raise RexenseError(
            "Gateway did not return complete endpoint name and area metadata"
        )

    async def async_shutdown(self) -> None:
        """Prevent late writes after unload and cancel queued registry changes."""
        self._stopping = True
        self._pending.clear()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
