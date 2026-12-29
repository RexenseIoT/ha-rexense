import { translator } from "./strings.js";
import { escapeHtml as escape, graphSvg } from "./topology.js";
import { deviceState, filterDevices } from "./devices.js";

const brandIcon = new URL("../brand/icon.png", import.meta.url).href;
const TABS = ["overview", "subdevices", "network", "pairing"];
const canManage = (gateway) => gateway?.loaded && !gateway.reauth_required;
const valueText = (value) =>
  value === undefined || value === null || value === "" ? "—" : String(value);

class RexensePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `<link rel="stylesheet" href="${new URL("./panel.css", import.meta.url)}"><div id="root"></div>`;
    this._root = this.shadowRoot.querySelector("#root");
    this._gateways = [];
    this._tab = "overview";
    this._form = {
      mode: "accept_all",
      duration: "60",
      install_code: "",
      mac: "",
      whitelist: "",
    };
    this._generation = 0;
    this._zoom = 1;
    this._showQuality = true;
    this._deviceSearch = "";
    this._deviceFilter = "all";
    this._root.addEventListener("click", (event) => this._click(event));
    this._root.addEventListener("change", (event) => this._change(event));
    this._root.addEventListener("input", (event) => {
      if (event.target.closest(".endpoint-form"))
        event.target.dataset.dirty = "true";
      if (event.target.name in this._form)
        this._form[event.target.name] = event.target.value;
      if (event.target.id === "device-search") {
        this._deviceSearch = event.target.value;
        this._renderDeviceResults();
      }
    });
    this._root.addEventListener("submit", (event) => {
      if (event.target.matches(".endpoint-form")) {
        event.preventDefault();
        this._saveEndpoint(event.target);
      }
    });
    this._root.addEventListener("keydown", (event) => this._keydown(event));
    for (const name of ["hass-more-info", "show-dialog"])
      this._root.addEventListener(name, () =>
        this._root.querySelector("#node-dialog")?.close(),
      );
  }

  set hass(value) {
    const languageChanged = this._hass?.language !== value.language;
    if (this._hass && this._hass.connection !== value.connection) {
      this._stopWatchingGateways();
      this._generation += 1;
    }
    this._hass = value;
    this._t = translator(value.language);
    this._initialize();
    if (languageChanged && this._started) this._render();
    this._updateEntityStates();
  }

  set narrow(value) {
    this._narrow = value;
  }
  set route(value) {
    this._route = value;
  }

  connectedCallback() {
    this._connected = true;
    this._resizeObserver = new ResizeObserver(() => this._drawGraph());
    this._resizeObserver.observe(this);
    this._initialize();
    this._timer = window.setInterval(() => {
      if (!this._snapshot || document.hidden) return;
      if (this._tab === "subdevices") {
        if (
          !this._devicePolling &&
          !this._busy &&
          !this._deviceError &&
          Date.now() - (this._lastDevicePoll || 0) >= 5000
        )
          this._pollDevices();
        return;
      }
      if (this._tab !== "pairing") return;
      this._renderPairingStatus();
      if (
        !this._pairError &&
        !this._polling &&
        !this._applying &&
        Date.now() - (this._lastPoll || 0) >= 5000
      )
        this._pollPairing();
    }, 1000);
  }

  disconnectedCallback() {
    this._connected = false;
    this._stopWatchingGateways();
    this._generation += 1;
    window.clearInterval(this._timer);
    this._resizeObserver?.disconnect();
  }

  _initialize() {
    if (!this._connected || !this._hass || this._started) return;
    this._started = true;
    this._busy = true;
    this._error = "";
    this._render();
    let initial = true;
    const watch = this._hass.connection.subscribeMessage(
      (gateways) => {
        if (this._gatewayWatch !== watch) return;
        this._updateGateways(gateways, initial);
        initial = false;
      },
      { type: "rexense/gateways/subscribe" },
    );
    this._gatewayWatch = watch;
    watch.catch((error) => {
      if (this._gatewayWatch !== watch) return;
      this._error = this._errorText(error);
      this._busy = false;
      this._render();
    });
  }

  _stopWatchingGateways() {
    const watch = this._gatewayWatch;
    this._gatewayWatch = null;
    this._started = false;
    // The panel may have closed before HA acknowledged the subscription.
    watch?.then((unsubscribe) => unsubscribe()).catch(() => {});
  }

  _errorText(error) {
    return this._t(
      error?.code in
        {
          cannot_connect: 1,
          auth_failed: 1,
          unauthorized: 1,
          not_found: 1,
          not_ready: 1,
          invalid_format: 1,
          gateway_error: 1,
          invalid_device: 1,
        }
        ? error.code
        : "error",
    );
  }

  _updateGateways(gateways, initial) {
    const previous = this._gateways.find(
      (gateway) => gateway.entry_id === this._entryId,
    );
    this._gateways = gateways;
    const query = new URL(window.location.href).searchParams;
    const requested =
      query.get("entry_id") ||
      query.get("config_entry") ||
      this._route?.path?.split("/").filter(Boolean).at(-1);
    const entry =
      gateways.find((gateway) => gateway.entry_id === (initial ? requested : this._entryId)) ||
      gateways.find((gateway) => gateway.entry_id === this._entryId) ||
      gateways[0];
    if (!entry) {
      this._generation += 1;
      this._entryId = null;
      this._snapshot = null;
      this._busy = false;
      this._error = "";
      this._render();
    } else if (
      initial ||
      entry.entry_id !== this._entryId ||
      previous?.loaded !== entry.loaded ||
      previous?.reauth_required !== entry.reauth_required
    ) {
      this._selectGateway(entry.entry_id);
    } else if (!entry.loaded && previous?.state !== entry.state) {
      this._render();
    } else {
      // Updating a different entry must not close a dialog or reset a form.
      const picker = this._root.querySelector("#gateway-select");
      if (picker) picker.innerHTML = this._gatewayOptions();
    }
  }

  _gatewayOptions() {
    return this._gateways.map((gateway) => {
      const status = gateway.reauth_required
        ? "authRequired"
        : gateway.state === "setup_retry" ? "retrying" : "notLoaded";
      const label = canManage(gateway) ? gateway.title : `${gateway.title} · ${this._t(status)}`;
      return `<option value="${escape(gateway.entry_id)}" ${gateway.entry_id === this._entryId ? "selected" : ""}>${escape(label)}</option>`;
    }).join("");
  }

  async _selectGateway(entryId) {
    this._entryId = entryId;
    this._error = "";
    this._busy = false;
    this._applying = false;
    this._snapshot = null;
    this._network = null;
    this._inventory = null;
    this._deviceError = "";
    this._deviceMessage = "";
    this._pendingRemoval = null;
    this._deviceSearch = "";
    this._deviceFilter = "all";
    this._removalTarget = null;
    this._pairing = null;
    this._pairError = "";
    this._message = "";
    this._form.install_code = "";
    this._generation += 1;
    const url = new URL(window.location.href);
    url.searchParams.set("entry_id", entryId);
    window.history.replaceState(window.history.state, "", url);
    if (canManage(this._gateways.find((gateway) => gateway.entry_id === entryId))) {
      await this._refresh(false);
    } else {
      this._render();
    }
  }

  async _call(type, data = {}) {
    return this._hass.callWS({ type, entry_id: this._entryId, ...data });
  }

  async _refresh(refreshInfo = true) {
    const entry = this._gateways.find((gateway) => gateway.entry_id === this._entryId);
    if (!canManage(entry)) return;
    const generation = ++this._generation;
    const tab = this._tab;
    this._busy = true;
    this._error = "";
    this._pairError = "";
    this._deviceError = "";
    this._render();
    try {
      const snapshot = await this._call("rexense/gateway", {
        refresh: refreshInfo,
      });
      if (!this._connected || generation !== this._generation) return;
      this._snapshot = snapshot;
      if (tab === "network") {
        const network = await this._call("rexense/topology");
        if (generation === this._generation) this._network = network;
      } else if (tab === "subdevices") {
        const inventory = await this._call("rexense/devices", {
          refresh: refreshInfo,
        });
        if (generation === this._generation) {
          this._inventory = inventory;
          this._lastDevicePoll = Date.now();
        }
      } else if (tab === "pairing") {
        await this._pollPairing();
      }
    } catch (error) {
      if (generation === this._generation) this._error = this._errorText(error);
    } finally {
      if (this._connected && generation === this._generation) {
        this._busy = false;
        this._render();
      }
    }
  }

  async _pollDevices() {
    const generation = this._generation;
    this._devicePolling = true;
    this._lastDevicePoll = Date.now();
    try {
      const inventory = await this._call("rexense/devices");
      if (!this._connected || generation !== this._generation) return;
      this._inventory = inventory;
      this._deviceError = "";
    } catch (error) {
      if (generation === this._generation)
        this._deviceError = this._errorText(error);
    } finally {
      this._devicePolling = false;
      if (this._connected && generation === this._generation)
        this._renderDeviceResults();
      this._updateDeviceDialog();
    }
  }

  async _pollPairing() {
    const generation = this._generation;
    this._lastPoll = Date.now();
    this._polling = true;
    try {
      const snapshot = await this._call("rexense/gateway");
      if (!this._connected || generation !== this._generation) return;
      this._snapshot = snapshot;
      if (snapshot.connected) {
        const status = await this._call("rexense/pairing/status");
        if (!this._connected || generation !== this._generation) return;
        this._pairing = status;
        this._pairingReadAt = Date.now();
      } else {
        this._pairing = null;
      }
      this._pairError = "";
    } catch (error) {
      if (generation === this._generation)
        this._pairError = this._errorText(error);
    } finally {
      this._polling = false;
      if (this._connected && generation === this._generation)
        this._renderPairingStatus();
    }
  }

  async _setPairing(stop) {
    if (this._applying) return;
    const form = this._root.querySelector("#pairing-form");
    if (!stop && !form.reportValidity()) return;
    const generation = this._generation;
    const params = stop
      ? { mode: "idle" }
      : {
          mode: this._form.mode,
          duration: Number(this._form.duration),
          install_code: this._form.install_code.trim(),
          mac: this._form.mac.trim(),
          mac_list: this._form.whitelist.split(/[\s,;]+/).filter(Boolean),
        };
    this._applying = true;
    this._message = "";
    this._pairError = "";
    this._render();
    try {
      const status = await this._call("rexense/pairing/set", params);
      if (!this._connected || generation !== this._generation) return;
      this._pairing = status;
      this._pairingReadAt = Date.now();
      this._lastPoll = Date.now();
      this._message = this._t("changed");
      this._form.install_code = "";
    } catch (error) {
      if (generation === this._generation)
        this._pairError = this._errorText(error);
    } finally {
      this._applying = false;
      if (this._connected && generation === this._generation) this._render();
    }
  }

  _click(event) {
    const node = event.target.closest("[data-node]");
    if (node) {
      this._openNode(node.dataset.node);
      return;
    }
    const device = event.target.closest("[data-device]");
    if (device) {
      this._openDevice(device.dataset.device);
      return;
    }
    const target = event.target.closest("[data-action]");
    if (!target || target.disabled) return;
    const action = target.dataset.action;
    if (action === "menu")
      this.dispatchEvent(
        new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }),
      );
    else if (action === "refresh") this._refresh();
    else if (action === "tab") {
      this._tab = target.dataset.tab;
      this._message = "";
      this._refresh(false);
    } else if (action === "remove-device") {
      this._confirmRemoval(target.dataset.mac);
    } else if (action === "remove-confirm") {
      this._removeDevice();
    } else if (action === "remove-cancel") {
      this._root.querySelector("#remove-dialog")?.close();
      this._removalTarget = null;
    } else if (action === "entity") {
      this._root.querySelector("dialog")?.close();
      this.dispatchEvent(
        new CustomEvent("hass-more-info", {
          detail: { entityId: target.dataset.entity },
          bubbles: true,
          composed: true,
        }),
      );
    } else if (action === "pair-start") this._setPairing(false);
    else if (action === "pair-stop") this._setPairing(true);
    else if (
      action === "zoom-in" ||
      action === "zoom-out" ||
      action === "fit"
    ) {
      this._zoom =
        action === "fit"
          ? 1
          : Math.min(
              4,
              Math.max(1, this._zoom + (action === "zoom-in" ? 0.5 : -0.5)),
            );
      this._applyZoom();
    } else if (action === "close-node")
      this._root.querySelector("dialog")?.close();
  }

  _change(event) {
    const input = event.target;
    if (input.id === "gateway-select") this._selectGateway(input.value);
    else if (input.id === "device-filter") {
      this._deviceFilter = input.value;
      this._renderDeviceResults();
    } else if (input.name === "mode") {
      this._form.mode = input.value;
      this._render();
      this._root.querySelector('[name="mode"]')?.focus();
    } else if (input.id === "show-quality") {
      this._showQuality = input.checked;
      this._render();
      this._root.querySelector("#show-quality")?.focus();
    }
  }

  _keydown(event) {
    if (
      event.target.matches("[data-node]") &&
      ["Enter", " "].includes(event.key)
    ) {
      event.preventDefault();
      this._openNode(event.target.dataset.node);
    }
    if (
      event.target.getAttribute("role") === "tab" &&
      ["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)
    ) {
      event.preventDefault();
      const current = TABS.indexOf(this._tab);
      const index =
        event.key === "Home"
          ? 0
          : event.key === "End"
            ? TABS.length - 1
            : (current + (event.key === "ArrowRight" ? 1 : TABS.length - 1)) %
              TABS.length;
      this._tab = TABS[index];
      this._refresh(false);
      this._root.querySelector(`[data-tab="${this._tab}"]`)?.focus();
    }
  }

  _render() {
    if (!this._t) return;
    const focusedId = this.shadowRoot.activeElement?.id;
    const t = this._t;
    const entry = this._gateways.find(
      (gateway) => gateway.entry_id === this._entryId,
    );
    let status = this._busy ? "loading" : "not_ready";
    if (entry?.state === "setup_retry") status = "waitingGateway";
    if (entry?.state === "setup_in_progress") status = "connectingGateway";
    if (entry?.reauth_required) status = "auth_failed";
    const backUrl = entry?.reauth_required
      ? "/config/integrations/integration/rexense"
      : "/config/integrations/dashboard";
    const connectionState = entry?.reauth_required
      ? "authRequired"
      : this._snapshot?.connected ? "connected" : "offline";
    let content = "";
    if (!this._gateways.length) {
      content = `<section class="card empty"><h2>${t(this._busy ? "loading" : "noGateways")}</h2>${this._busy ? "" : `<p class="muted">${t("addGateway")}</p><a class="button" href="/config/integrations/dashboard">${t("back")}</a>`}</section>`;
    } else {
      content = `<div class="gateway-bar"><div class="gateway-picker"><label for="gateway-select">${t("gateway")}</label><select id="gateway-select" ${this._applying ? "disabled" : ""}>${this._gatewayOptions()}</select><span id="connection-state" class="badge ${this._snapshot?.connected ? "online" : "offline"}">${t(connectionState)}</span></div><div class="actions"><button class="button" data-action="refresh" ${!canManage(entry) || this._busy || this._applying ? "disabled" : ""}>↻ ${t(this._busy ? "refreshing" : "refresh")}</button>${entry ? `<a class="button" href="${escape(entry.web_url)}" target="_blank" rel="noopener noreferrer">${t("openWeb")} ↗</a>` : ""}</div></div><div class="tabs" role="tablist">${TABS.map((tab) => `<button class="tab" role="tab" id="tab-${tab}" aria-controls="tab-content" aria-selected="${tab === this._tab}" tabindex="${tab === this._tab ? 0 : -1}" data-action="tab" data-tab="${tab}">${t(tab)}</button>`).join("")}</div><section id="tab-content" role="tabpanel" aria-labelledby="tab-${this._tab}" aria-busy="${Boolean(this._busy)}">${this._snapshot ? (this._tab === "overview" ? this._overview() : this._tab === "subdevices" ? this._subdevicesView() : this._tab === "network" ? this._networkView() : this._pairingView()) : `<div class="card empty"><p>${t(status)}</p></div>`}</section>`;
    }
    this._root.innerHTML = `<header class="toolbar"><button class="menu" data-action="menu" aria-label="${t("menu")}">☰</button><img class="brand" src="${escape(brandIcon)}" alt="Rexense"><h1>Rexense · ${t("title")}</h1><a class="back" href="${backUrl}">${t("back")}</a></header><main><div class="notice error" role="alert">${escape(this._error)}</div>${content}</main><dialog id="node-dialog" aria-labelledby="device-dialog-title"></dialog><dialog id="remove-dialog" aria-labelledby="remove-title"></dialog>`;
    this._drawGraph();
    this._renderPairingStatus();
    this._renderDeviceResults();
    this._nativeCard = null;
    if (focusedId)
      this.shadowRoot.getElementById(focusedId)?.focus({ preventScroll: true });
  }

  _rows(rows) {
    return `<dl>${rows.map(([label, value]) => `<dt>${escape(this._t(label))}</dt><dd>${escape(valueText(value))}</dd>`).join("")}</dl>`;
  }

  _uptime(value) {
    if (typeof value !== "number" || value < 0) return "—";
    const seconds = Math.floor(value);
    if (seconds >= 86400)
      return this._t("days", {
        days: Math.floor(seconds / 86400),
        hours: Math.floor((seconds % 86400) / 3600),
      });
    if (seconds >= 3600)
      return this._t("hours", {
        hours: Math.floor(seconds / 3600),
        minutes: Math.floor((seconds % 3600) / 60),
      });
    return this._t("minutes", {
      minutes: Math.floor(seconds / 60),
      seconds: seconds % 60,
    });
  }

  _time(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? "—"
      : date.toLocaleString(this._hass.language);
  }

  _boolean(value) {
    return typeof value === "boolean"
      ? this._t(value ? "yes" : "no")
      : undefined;
  }

  _overview() {
    const t = this._t;
    const data = this._snapshot;
    const system = data.system;
    const mesh = data.zigbee;
    const memory = system.memory;
    const memoryText =
      Number.isFinite(memory.free_kb) && Number.isFinite(memory.total_kb)
        ? `${(memory.free_kb / 1024).toFixed(1)} / ${(memory.total_kb / 1024).toFixed(1)} MiB`
        : undefined;
    const interfaces = Object.entries(data.network)
      .filter(([, info]) => Object.keys(info).length)
      .map(
        ([name, info]) =>
          `<section class="card"><h3>${t({ eth: "ethernet", sta: "wifi", ap: "accessPoint" }[name])}</h3>${this._rows(
            [
              ["ip", info.ip],
              ["mac", info.mac],
              [
                "link",
                this._boolean(info.link ?? info.connected ?? info.enable),
              ],
              ...("mask" in info
                ? [
                    ["subnet", info.mask],
                    ["route", info.gateway],
                    ["dns", info.dns],
                  ]
                : []),
              ...("ssid" in info ? [["ssid", info.ssid]] : []),
              ...("rssi" in info ? [["rssi", `${info.rssi} dBm`]] : []),
              ...("clients" in info ? [["clients", info.clients]] : []),
            ],
          )}</section>`,
      )
      .join("");
    return `<div class="grid"><section class="card"><div class="heading-row"><h2>${escape(system.model || data.title)}</h2>${data.device_id ? `<a href="/config/devices/device/${escape(data.device_id)}">${t("haLink")} ↗</a>` : ""}</div><p class="muted">${t("deviceCount", { devices: data.device_count, endpoints: data.endpoint_count })}</p>${this._rows(
      [
        ["serial", system.sn],
        ["hardware", system.hw_version],
        ["software", system.sw_version],
        ["taxonomy", data.taxonomy_version],
        ["uptime", this._uptime(system.uptime)],
        ["appUptime", this._uptime(system.app_uptime)],
        ["memory", memoryText],
        ["timezone", system.time.timezone],
      ],
    )}</section><section class="card"><h2>${t("zigbee")}</h2>${this._rows([
      [
        "networkState",
        mesh.nwk_state === 2
          ? t("formed")
          : mesh.nwk_state === 0
            ? t("notFormed")
            : mesh.nwk_state,
      ],
      ["channel", mesh.channel],
      ["pan", mesh.pan_id],
      ["extendedPan", mesh.ext_pan_id],
      ["mac", mesh.mac],
      ["nodeId", mesh.node_id],
      ["txPower", mesh.tx_power == null ? undefined : `${mesh.tx_power} dBm`],
      [
        "securityMode",
        mesh.secure_mode === 1
          ? t("trustCenter")
          : mesh.secure_mode === 2
            ? t("distributed")
            : mesh.secure_mode,
      ],
    ])}</section>${interfaces}<section class="card"><h3>${t("radio")}</h3>${this._rows(
      [
        ["firmwareName", data.rcp.fw_name],
        ["radioVersion", data.rcp.version],
        ["datecode", data.rcp.datecode],
        ["mac", data.rcp.mac],
        ["radioId", data.rcp.uni],
      ],
    )}</section><section class="card wide"><h3>${t("devices")}</h3>${this._devicesTable(data.devices)}</section></div><p class="footer-note">${escape(t("updated", { time: this._time(data.updated_at) }))} · ${t("cached")}</p>`;
  }

  _subdevicesView() {
    const t = this._t;
    return `<section class="card"><div class="heading-row"><h2>${t("allSubdevices")}</h2><span id="device-result-count" class="muted" aria-live="polite"></span></div><p class="muted">${t("subdevicesHelp")}</p><div class="device-filters"><div class="field"><label for="device-search">${t("searchDevices")}</label><input id="device-search" type="search" value="${escape(this._deviceSearch)}" placeholder="${t("searchDevicesHelp")}" autocomplete="off"></div><div class="field"><label for="device-filter">${t("filterDevices")}</label><select id="device-filter">${["all", "online", "offline", "unknown", "no_entities"].map((status) => `<option value="${status}" ${this._deviceFilter === status ? "selected" : ""}>${t(`filter_${status}`)}</option>`).join("")}</select></div></div><p id="devices-offline" class="notice"></p><div id="device-message" class="notice" role="status"></div><div id="device-error" class="notice error" role="alert"></div><div id="device-results"></div><p id="devices-updated" class="footer-note"></p></section>`;
  }

  _deviceStateLabel(state) {
    return this._t(
      {
        online: "deviceOnline",
        offline: "deviceOffline",
        unknown: "unknown",
        unavailable: "unavailable",
      }[state],
    );
  }

  _renderDeviceResults() {
    const results = this._root.querySelector("#device-results");
    if (!results) return;
    const t = this._t;
    const inventory = this._inventory;
    if (
      this._pendingRemoval &&
      inventory &&
      !inventory.devices.some((device) => device.mac === this._pendingRemoval)
    ) {
      this._deviceMessage = t("deviceRemoved");
      this._pendingRemoval = null;
    }
    const devices = inventory
      ? filterDevices(
          inventory.devices,
          this._deviceSearch,
          this._deviceFilter,
          inventory.connected,
        )
      : [];
    const count = inventory
      ? t("filteredDeviceCount", {
          shown: devices.length,
          total: inventory.devices.length,
        })
      : "";
    this._root.querySelector("#device-result-count").textContent = count;
    this._root.querySelector("#device-message").textContent =
      this._deviceMessage || "";
    this._root.querySelector("#device-error").textContent =
      this._deviceError || "";
    this._root.querySelector("#devices-offline").textContent =
      inventory && !inventory.connected ? t("devicesDisconnected") : "";
    this._root.querySelector("#devices-updated").textContent = inventory
      ? t("updated", { time: this._time(inventory.updated_at) })
      : "";
    let markup;
    if (!inventory)
      markup = `<p class="muted">${t(this._busy ? "loading" : "unavailable")}</p>`;
    else if (!devices.length)
      markup = `<div class="empty"><h3>${t(inventory.devices.length ? "noDeviceMatches" : "noDevices")}</h3></div>`;
    else
      markup = `<div class="table-scroll"><table class="subdevice-table"><thead><tr><th>${t("name")}</th><th>${t("model")}</th><th>${t("address")}</th><th>${t("state")}</th><th>${t("endpointCount")}</th><th>${t("entityCount")}</th><th>${t("manage")}</th><th>${t("removeDevice")}</th></tr></thead><tbody>${devices
        .map((device) => {
          const state = deviceState(device, inventory.connected);
          return `<tr><td><button class="text-button" data-device="${escape(device.mac)}">${escape(device.name)}</button>${device.area ? `<div class="muted small">${escape(device.area)}</div>` : ""}</td><td>${escape(valueText(device.model))}</td><td class="mono">${escape(device.mac)}</td><td><span class="badge ${state === "online" ? "online" : "offline"}">${escape(this._deviceStateLabel(state))}</span></td><td>${device.endpoints.length}</td><td>${device.entities.length}</td><td>${device.device_id ? `<a href="/config/devices/device/${escape(device.device_id)}">${t("openDevice")}</a>` : `<span class="muted">${t("noEntities")}</span>`}</td><td>${device.removable ? this._removeButton(device) : ""}</td></tr>`;
        })
        .join("")}</tbody></table></div>`;
    if (
      this._deviceResults !== results ||
      this._deviceResultsMarkup !== markup
    ) {
      const focused = this.shadowRoot.activeElement?.dataset.device;
      results.innerHTML = markup;
      this._deviceResults = results;
      this._deviceResultsMarkup = markup;
      if (focused)
        [...results.querySelectorAll("[data-device]")]
          .find((node) => node.dataset.device === focused)
          ?.focus({ preventScroll: true });
    }
  }

  _entityState(entityId, disabled) {
    if (disabled) return this._t("disabledEntity");
    const state = this._hass.states[entityId];
    if (!state) return this._t("unavailable");
    const value = ["on", "off", "unknown", "unavailable"].includes(state.state)
      ? this._t(state.state)
      : state.state;
    return `${value}${state.attributes.unit_of_measurement ? ` ${state.attributes.unit_of_measurement}` : ""}`;
  }

  _updateEntityStates() {
    if (!this._hass || !this._t) return;
    if (this._nativeCard?.isConnected) this._nativeCard.hass = this._hass;
    for (const node of this._root.querySelectorAll("[data-entity-state]")) {
      node.textContent = this._entityState(
        node.dataset.entityState,
        node.dataset.disabled === "true",
      );
    }
    for (const node of this._root.querySelectorAll('[data-action="entity"]')) {
      node.disabled =
        node.dataset.disabled === "true" ||
        !this._hass.states[node.dataset.entity];
    }
  }

  _openDevice(mac) {
    const device = this._inventory?.devices.find(
      (candidate) => candidate.mac === mac,
    );
    if (!device) return;
    const t = this._t;
    const dialog = this._root.querySelector("#node-dialog");
    this._nativeCard = null;
    dialog.dataset.deviceMac = mac;
    dialog.innerHTML = `<div class="device-dialog-header"><div class="dialog-heading"><h2 id="device-dialog-title">${escape(device.name)}</h2><button class="button" data-action="close-node" aria-label="${t("close")}">×</button></div>${device.removable ? `<div class="actions">${this._removeButton(device)}</div>` : ""}</div><section class="device-section"><h3>${t("entityControls")}</h3><div class="native-controls"></div><p class="native-error muted" role="status"></p>${device.entities.length ? `<ul class="entity-list">${device.entities.map((entity) => `<li data-native-covered="${!entity.disabled && Boolean(this._hass.states[entity.entity_id])}"><button class="text-button entity-button" data-action="entity" data-entity="${escape(entity.entity_id)}" data-disabled="${entity.disabled}" ${entity.disabled || !this._hass.states[entity.entity_id] ? "disabled" : ""}><span>${escape(entity.name)}<small>${escape(entity.entity_id)}</small></span><span class="entity-state" data-entity-state="${escape(entity.entity_id)}" data-disabled="${entity.disabled}">${escape(this._entityState(entity.entity_id, entity.disabled))}</span></button></li>`).join("")}</ul>` : `<p class="muted">${t("noEntityControls")}</p>`}</section><section class="device-section"><h3>${t("details")}</h3><div class="device-facts">${this._deviceFacts(device)}</div></section><section class="device-section"><h3>${t("endpoints")}</h3><p class="muted small">${t("endpointSyncHelp")}</p>${device.endpoints.length ? device.endpoints.map((endpoint) => this._endpointForm(endpoint)).join("") : `<p class="muted">${t("noEndpoints")}</p>`}</section><div class="actions">${device.device_id ? `<a class="button" href="/config/devices/device/${escape(device.device_id)}">${t("openDevice")}</a>` : ""}<button class="button" data-action="close-node">${t("close")}</button></div>`;
    dialog.showModal();
    this._mountNativeControls(device, dialog);
  }

  _deviceFacts(device) {
    const t = this._t;
    const hex = (value) =>
      Number.isInteger(value)
        ? `0x${value.toString(16).padStart(4, "0").toUpperCase()}`
        : undefined;
    return this._rows([
      ["mac", device.mac],
      ["modelId", device.model_id],
      ["manufacturer", device.mfg_name],
      ["firmware", device.sw_build_id],
      ["protocol", device.protocol],
      ["type", device.node_type ? t(device.node_type) : undefined],
      ["shortAddress", hex(device.node_id)],
      ["manufacturerCode", hex(device.mfg_code)],
      [
        "lastRssi",
        device.rssi === undefined ? undefined : `${device.rssi} dBm`,
      ],
      ["lastLqi", device.lqi],
      [
        "lastCommunication",
        device.last_comm_time
          ? this._dateTime(device.last_comm_time * 1000)
          : undefined,
      ],
      [
        "haReceived",
        device.ha_received_at
          ? this._dateTime(device.ha_received_at)
          : undefined,
      ],
      [
        "offlineInterval",
        device.offline_interval_s === undefined
          ? undefined
          : t("seconds", { value: device.offline_interval_s }),
      ],
      ["area", device.area],
      [
        "state",
        this._deviceStateLabel(deviceState(device, this._inventory.connected)),
      ],
      ["endpointCount", device.endpoints.length],
      ["entityCount", device.entities.length],
    ]);
  }

  _dateTime(value) {
    const date = new Date(value);
    return Number.isNaN(date.getTime())
      ? "—"
      : date.toLocaleString(this._hass.locale?.language || this._hass.language);
  }

  _endpointForm(endpoint) {
    const t = this._t;
    const disabled = !this._inventory.connected ? "disabled" : "";
    return `<form class="endpoint-form" data-addr="${escape(endpoint.address)}"><fieldset ${disabled}><legend>${escape(endpoint.address)} · ${escape(endpoint.type)}</legend><div class="endpoint-fields"><label>${t("alias")}<input name="lalias" maxlength="255" value="${escape(endpoint.lalias || "")}" data-reported="${escape(endpoint.lalias || "")}"></label><label>${t("area")}<input name="larea" maxlength="255" value="${escape(endpoint.larea || "")}" data-reported="${escape(endpoint.larea || "")}"></label></div><p class="muted small">${endpoint.sync_entity_id ? `${t("syncEntity")}: <button type="button" class="text-button" data-action="entity" data-entity="${escape(endpoint.sync_entity_id)}">${escape(endpoint.sync_entity_id)}</button>` : t("noSyncEntity")}</p><div class="actions"><span class="metadata-status small" role="status">${endpoint.sync_error ? t("metadataFailed") : endpoint.sync_pending ? t("saving") : ""}</span><button type="submit" class="button">${t("save")}</button></div></fieldset></form>`;
  }

  _updateDeviceDialog() {
    const dialog = this._root.querySelector("#node-dialog");
    if (!dialog?.open || !dialog.dataset.deviceMac) return;
    const device = this._inventory?.devices.find(
      (item) => item.mac === dialog.dataset.deviceMac,
    );
    if (!device) {
      dialog.close();
      return;
    }
    const facts = dialog.querySelector(".device-facts");
    if (facts) facts.innerHTML = this._deviceFacts(device);
    for (const form of dialog.querySelectorAll(".endpoint-form")) {
      const endpoint = device.endpoints.find(
        (item) => item.address === form.dataset.addr,
      );
      form.querySelector("fieldset").disabled =
        !endpoint ||
        !this._inventory.connected ||
        form.dataset.saving === "true";
      if (!endpoint || form.dataset.saving === "true") continue;
      for (const input of form.querySelectorAll("input")) {
        input.dataset.reported = endpoint[input.name] || "";
        if (input.dataset.dirty !== "true")
          input.value = input.dataset.reported;
      }
      const status = form.querySelector(".metadata-status");
      if (endpoint.sync_error || endpoint.sync_pending) {
        status.textContent = this._t(
          endpoint.sync_error ? "metadataFailed" : "saving",
        );
      } else if (status.textContent === this._t("saving")) {
        status.textContent = "";
      }
    }
    for (const button of dialog.querySelectorAll(
      '[data-action="remove-device"]',
    ))
      button.disabled = !this._inventory.connected;
    for (const entity of device.entities) {
      const button = [...dialog.querySelectorAll(".entity-button")].find(
        (item) => item.dataset.entity === entity.entity_id,
      );
      if (button) button.firstElementChild.firstChild.textContent = entity.name;
    }
  }

  async _saveEndpoint(form) {
    if (form.dataset.saving === "true" || !form.reportValidity()) return;
    const changes = {};
    for (const input of form.querySelectorAll("input")) {
      if (input.value !== input.dataset.reported)
        changes[input.name] = input.value;
    }
    if (!Object.keys(changes).length) return;
    const generation = this._generation;
    form.dataset.saving = "true";
    form.querySelector("fieldset").disabled = true;
    const status = form.querySelector(".metadata-status");
    status.textContent = this._t("saving");
    try {
      const inventory = await this._call("rexense/endpoint/update", {
        addr: form.dataset.addr,
        ...changes,
      });
      if (!form.isConnected || generation !== this._generation) return;
      this._inventory = inventory;
      for (const input of form.querySelectorAll("input"))
        delete input.dataset.dirty;
      status.textContent = this._t("metadataSaved");
      this._renderDeviceResults();
    } catch {
      if (form.isConnected && generation === this._generation)
        status.textContent = this._t("metadataFailed");
    } finally {
      delete form.dataset.saving;
      if (form.isConnected && generation === this._generation)
        this._updateDeviceDialog();
    }
  }

  async _mountNativeControls(device, dialog) {
    const host = dialog.querySelector(".native-controls");
    const entities = device.entities.filter(
      (entity) => !entity.disabled && this._hass.states[entity.entity_id],
    );
    if (!entities.length) return;
    const generation = this._generation;
    try {
      if (!window.loadCardHelpers) {
        // Direct panel navigation may precede the native dashboard's lazy load.
        let ancestor = this.parentNode;
        while (ancestor && !window.loadCardHelpers) {
          const route = Object.values(
            ancestor.routerOptions?.routes || {},
          ).find((candidate) => candidate.tag === "ha-panel-lovelace");
          if (route?.load) await route.load();
          ancestor = ancestor.parentNode || ancestor.host;
        }
      }
      const helpers = await window.loadCardHelpers();
      if (!host.isConnected || !dialog.open || generation !== this._generation)
        return;
      const card = helpers.createCardElement({
        type: "entities",
        show_header_toggle: false,
        state_color: true,
        entities: entities.map((entity) => ({
          entity: entity.entity_id,
        })),
      });
      card.hass = this._hass;
      host.replaceChildren(card);
      this._nativeCard = card;
      dialog.querySelector(".entity-list").classList.add("native-ready");
    } catch {
      if (host.isConnected && generation === this._generation)
        dialog.querySelector(".native-error").textContent =
          this._t("nativeUnavailable");
    }
  }

  _removeButton(device) {
    return `<button class="button danger" data-action="remove-device" data-mac="${escape(device.mac)}" ${this._removing || !this._inventory?.connected ? "disabled" : ""}>${this._t("removeDevice")}</button>`;
  }

  _confirmRemoval(mac) {
    if (this._removing || !this._inventory?.connected) return;
    const device = this._inventory.devices.find((item) => item.mac === mac);
    if (!device?.removable) return;
    this._root.querySelector("#node-dialog")?.close();
    this._removalTarget = { mac, entryId: this._entryId };
    const dialog = this._root.querySelector("#remove-dialog");
    dialog.innerHTML = `<h2 id="remove-title">${this._t("removeDevice")}</h2><p>${escape(this._t("removeConfirm", { name: device.name, mac }))}</p><p class="muted">${this._t("removeRegistryNote")}</p><div class="notice error" role="alert"></div><div class="actions"><button class="button" data-action="remove-cancel" autofocus>${this._t("cancel")}</button><button class="button danger" data-action="remove-confirm">${this._t("removeDevice")}</button></div>`;
    dialog.oncancel = (event) => {
      if (this._removing) event.preventDefault();
      else this._removalTarget = null;
    };
    dialog.showModal();
    dialog.querySelector('[data-action="remove-cancel"]').focus();
  }

  async _removeDevice() {
    const target = this._removalTarget;
    if (!target || this._removing || target.entryId !== this._entryId) return;
    const generation = this._generation;
    const dialog = this._root.querySelector("#remove-dialog");
    this._removing = target.mac;
    dialog.querySelector(".error").textContent = "";
    for (const button of dialog.querySelectorAll("button"))
      button.disabled = true;
    dialog.querySelector('[data-action="remove-confirm"]').textContent =
      this._t("removing");
    try {
      const result = await this._call("rexense/device/remove", {
        mac: target.mac,
      });
      if (!this._connected || generation !== this._generation) return;
      this._inventory = result.inventory;
      this._network = null;
      this._pendingRemoval = result.status === "accepted" ? target.mac : null;
      this._deviceMessage = this._t(
        result.status === "removed" ? "deviceRemoved" : "removalAccepted",
      );
      this._deviceError = result.refresh_failed
        ? this._t("removalRefreshFailed")
        : "";
      this._removalTarget = null;
      dialog.close();
      this._renderDeviceResults();
      this._root.querySelector("#device-search")?.focus();
    } catch (error) {
      if (dialog.isConnected && generation === this._generation)
        dialog.querySelector(".error").textContent = this._errorText(error);
    } finally {
      this._removing = null;
      if (this._connected && generation === this._generation)
        this._renderDeviceResults();
      if (dialog.isConnected) {
        for (const button of dialog.querySelectorAll("button"))
          button.disabled = false;
        dialog.querySelector('[data-action="remove-confirm"]').textContent =
          this._t("removeDevice");
      }
    }
  }

  _devicesTable(devices) {
    const t = this._t;
    if (!devices.length) return `<p class="muted">${t("noDevices")}</p>`;
    return `<div class="table-scroll"><table><thead><tr><th>${t("name")}</th><th>${t("model")}</th><th>${t("address")}</th><th>${t("state")}</th></tr></thead><tbody>${devices.map((device) => `<tr><td>${device.device_id ? `<a href="/config/devices/device/${escape(device.device_id)}">${escape(device.name)}</a>` : escape(device.name)}</td><td>${escape(valueText(device.model))}</td><td class="mono">${escape(device.mac)}</td><td>${escape(device.state === "online" ? t("connected") : device.state === "offline" ? t("offline") : t("unknown"))}</td></tr>`).join("")}</tbody></table></div>`;
  }

  _networkView() {
    const t = this._t;
    const graph = this._network;
    if (!graph)
      return `<section class="card empty"><h2>${t(this._busy ? "loading" : "noTopology")}</h2><p class="muted">${t("noTopologyHelp")}</p></section>`;
    if (!graph.nodes.length)
      return `<section class="card empty"><h2>${t("noTopology")}</h2><p class="muted">${t("noTopologyHelp")}</p></section>`;
    return `<section class="card"><div class="heading-row"><h2>${t("topologyTitle")}</h2><span class="muted">${t("topologyCount", { nodes: graph.nodes.length, links: graph.links.length, chains: graph.chain_count })}</span></div><p class="muted">${t("topologyHelp")}</p><div class="graph-controls"><button data-action="zoom-in" aria-label="${t("zoomIn")}">+</button><button data-action="zoom-out" aria-label="${t("zoomOut")}">−</button><button data-action="fit">${t("fit")}</button><label class="checkbox-label"><input type="checkbox" id="show-quality" ${this._showQuality ? "checked" : ""}>${t("showQuality")}</label></div><div class="graph-scroll">${graphSvg(graph, t, this._showQuality)}</div><div class="legend">${["excellent", "good", "poor", "qualityUnknown", "ethernet", "membership"].map((key) => `<span><i class="${key}" aria-hidden="true"></i>${t(key)}</span>`).join("")}</div><div class="table-scroll"><table><thead><tr><th>${t("name")}</th><th>${t("type")}</th><th>${t("address")}</th><th>LQI</th><th>${t("inCost")} / ${t("outCost")}</th></tr></thead><tbody>${graph.nodes.map((node) => `<tr><td><button class="text-button" data-node="${escape(node.id)}">${escape(node.name)}</button></td><td>${t(node.type)}</td><td class="mono">${escape(node.id)}</td><td>${escape(valueText(node.lqi))}</td><td>${escape(valueText(node.in_cost))} / ${escape(valueText(node.out_cost))}</td></tr>`).join("")}</tbody></table></div><p class="footer-note">${escape(t("updated", { time: this._time(graph.updated_at) }))}</p></section>`;
  }

  _applyZoom() {
    const svg = this._root.querySelector(".graph-scroll svg");
    if (svg) {
      svg.style.width = `${this._zoom * 100}%`;
      svg.style.height = `${this._zoom * 100}%`;
    }
  }

  _drawGraph() {
    const container = this._root.querySelector(".graph-scroll");
    if (!container || !this._network) return;
    const width = container.clientWidth;
    const height = container.clientHeight;
    if (
      this._graphView?.container === container &&
      this._graphView.network === this._network &&
      this._graphView.width === width &&
      this._graphView.height === height &&
      this._graphView.quality === this._showQuality
    )
      return;
    this._graphView = {
      container,
      network: this._network,
      width,
      height,
      quality: this._showQuality,
    };
    container.innerHTML = graphSvg(this._network, this._t, this._showQuality, {
      width,
      height,
    });
    this._applyZoom();
  }

  _openNode(id) {
    const node = this._network?.nodes.find((candidate) => candidate.id === id);
    if (!node) return;
    const t = this._t;
    const dialog = this._root.querySelector("dialog");
    delete dialog.dataset.deviceMac;
    dialog.innerHTML = `<div class="dialog-heading"><h2 id="device-dialog-title">${escape(node.name)}</h2><button class="button" data-action="close-node" aria-label="${t("close")}">×</button></div>${this._rows(
      [
        ["address", node.id],
        ["type", t(node.type)],
        ["model", node.model],
        [
          "state",
          node.state === "online"
            ? t("connected")
            : node.state === "offline"
              ? t("offline")
              : t("unknown"),
        ],
        ["lqi", node.lqi],
        ["inCost", node.in_cost],
        ["outCost", node.out_cost],
        ["timeout", node.timeout],
      ],
    )}<div class="actions">${node.device_id ? `<a class="button" href="/config/devices/device/${escape(node.device_id)}">${t("openDevice")}</a>` : ""}<button class="button" data-action="close-node">${t("close")}</button></div>`;
    dialog.showModal();
  }

  _pairingView() {
    const t = this._t;
    const form = this._form;
    const fields = form.mode.includes("install_code")
      ? `<div class="field"><label for="install-code">${t("installCode")}</label><input id="install-code" name="install_code" type="password" autocomplete="off" required pattern="[0-9a-fA-F]{32}" value="${escape(form.install_code)}" aria-describedby="install-help"><small id="install-help">${t("installCodeHelp")}</small></div>`
      : "";
    const mac =
      form.mode === "install_code_mac"
        ? `<div class="field"><label for="device-mac">${t("deviceMac")}</label><input id="device-mac" name="mac" required value="${escape(form.mac)}" aria-describedby="mac-help"><small id="mac-help">${t("macHelp")}</small></div>`
        : "";
    const whitelist =
      form.mode === "white_list"
        ? `<div class="field"><label for="whitelist">${t("whitelist")}</label><textarea id="whitelist" name="whitelist" required aria-describedby="whitelist-help">${escape(form.whitelist)}</textarea><small id="whitelist-help">${t("whitelistHelp")}</small></div>`
        : "";
    return `<div class="pairing-layout"><section class="card"><h2>${t("pairingTitle")}</h2><p class="muted">${t("pairingHelp")}</p><div class="pair-status"><h3 id="pairing-status" role="status"></h3><p id="pairing-remaining" class="countdown" aria-live="off"></p><p id="pairing-mode" class="muted"></p></div><div id="pairing-error" class="notice error" role="alert">${escape(this._pairError)}</div><div class="notice success" role="status">${escape(this._message)}</div><form id="pairing-form"><div class="field"><label for="pairing-mode-select">${t("mode")}</label><select id="pairing-mode-select" name="mode">${["accept_all", "install_code", "install_code_mac", "white_list"].map((mode) => `<option value="${mode}" ${form.mode === mode ? "selected" : ""}>${t(mode)}</option>`).join("")}</select></div><div class="field"><label for="duration">${t("duration")}</label><input id="duration" name="duration" type="number" min="1" max="3600" step="1" required value="${escape(form.duration)}" aria-describedby="duration-help"><small id="duration-help">${t("durationHelp")}</small></div>${fields}${mac}${whitelist}<div class="actions"><button class="button primary" type="button" data-action="pair-start">${t(this._applying ? "applying" : "startPairing")}</button><button class="button danger" type="button" data-action="pair-stop">${t("stopPairing")}</button></div></form></section><section class="card"><h3>${t("pairedDevices")}</h3><p id="pairing-device-count" class="muted"></p><div id="pairing-device-list"></div></section></div>`;
  }

  _renderPairingStatus() {
    const status = this._root.querySelector("#pairing-status");
    if (!status || !this._snapshot) return;
    const t = this._t;
    const remaining = this._pairing
      ? Math.max(
          0,
          this._pairing.remaining -
            Math.floor((Date.now() - this._pairingReadAt) / 1000),
        )
      : 0;
    const key =
      !this._pairing || (this._pairing.active && !remaining)
        ? "pairingUnknown"
        : this._pairing.active
          ? "pairingActive"
          : "pairingClosed";
    const label = this._snapshot.connected ? t(key) : t("pairOffline");
    if (status.textContent !== label) status.textContent = label;
    this._root.querySelector("#pairing-remaining").textContent = this._pairing
      ?.active
      ? t("remaining", { seconds: remaining })
      : "";
    this._root.querySelector("#pairing-mode").textContent = this._pairing
      ? `${t("mode")}: ${t(this._pairing.mode)}`
      : "";
    this._root.querySelector("#pairing-error").textContent =
      this._pairError || "";
    this._root.querySelector("#pairing-device-count").textContent = t(
      "deviceCount",
      {
        devices: this._snapshot.device_count,
        endpoints: this._snapshot.endpoint_count,
      },
    );
    const deviceList = this._root.querySelector("#pairing-device-list");
    const markup = `<ul class="device-list">${this._snapshot.devices.map((device) => `<li>${device.device_id ? `<a href="/config/devices/device/${escape(device.device_id)}">${escape(device.name)}</a>` : `<span>${escape(device.name)}</span>`}<span class="status-text">${t(device.state === "online" ? "connected" : "offline")}</span></li>`).join("")}</ul>`;
    if (this._pairList !== deviceList || this._pairListMarkup !== markup) {
      deviceList.innerHTML = markup;
      this._pairList = deviceList;
      this._pairListMarkup = markup;
    }
    for (const button of this._root.querySelectorAll(
      '[data-action="pair-start"], [data-action="pair-stop"]',
    ))
      button.disabled = Boolean(this._applying || !this._snapshot.connected);
    const connection = this._root.querySelector("#connection-state");
    connection.textContent = t(
      this._snapshot.connected ? "connected" : "offline",
    );
    connection.className = `badge ${this._snapshot.connected ? "online" : "offline"}`;
  }
}

if (!customElements.get("rexense-panel"))
  customElements.define("rexense-panel", RexensePanel);
