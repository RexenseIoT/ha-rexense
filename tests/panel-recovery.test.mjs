import assert from "node:assert/strict";
import { setImmediate as settle } from "node:timers/promises";
import test from "node:test";

// Exercise the actual HA custom element lifecycle and WS protocol in Node.
const elements = new Map();
globalThis.customElements = {
  get: (name) => elements.get(name),
  define: (name, type) => elements.set(name, type),
};
globalThis.HTMLElement = class {
  attachShadow() {
    this.shadowRoot = { querySelector: () => ({ addEventListener() {}, querySelector: () => null }) };
  }
};
globalThis.ResizeObserver = class { observe() {} disconnect() {} };
globalThis.window = {
  location: new URL("http://localhost/rexense"),
  history: { replaceState() {} },
  setInterval() {}, clearInterval() {},
};
await import("../custom_components/rexense/frontend/panel.js");

test("a rejected key points to the affected gateway's HA reconfiguration flow", async () => {
  const Panel = customElements.get("rexense-panel");
  const panel = new Panel();
  panel._updateEntityStates = () => {};
  let publish;
  panel.hass = {
    language: "zh-Hans",
    connection: {
      async subscribeMessage(notify) {
        publish = notify;
        return () => {};
      },
    },
    async callWS() {
      return { title: "RG5100", connected: true };
    },
  };
  panel.connectedCallback();
  const gateway = {
    entry_id: "one", title: "RG5100", state: "setup_error",
    loaded: false, reauth_required: true,
  };
  publish([gateway]);
  await settle();
  assert.match(panel._root.innerHTML, /重新配置/);
  assert.match(panel._root.innerHTML, /href="\/config\/integrations\/integration\/rexense"/);
  assert.doesNotMatch(panel._root.innerHTML, /网关集成未加载|重新添加网关/);

  const loaded = { ...gateway, state: "loaded", loaded: true, reauth_required: false };
  panel._overview = () => "Connected";
  publish([loaded]);
  await settle();
  assert.doesNotMatch(panel._root.innerHTML, /重新配置/);
  assert.match(panel._root.innerHTML, /badge online/);
  publish([{ ...loaded, reauth_required: true }]);
  await settle();
  assert.match(panel._root.innerHTML, /重新配置/);
  assert.doesNotMatch(panel._root.innerHTML, /badge online/);
  assert.equal(panel._snapshot, null);
  assert.match(panel._root.innerHTML, /data-action="refresh" disabled/);
  publish([loaded]);
  await settle();
  assert.doesNotMatch(panel._root.innerHTML, /重新配置/);
  assert.match(panel._root.innerHTML, /badge online/);
  panel.disconnectedCallback();
});

test("an open panel recovers the selected gateway after an offline HA start", async () => {
  const Panel = customElements.get("rexense-panel");
  const panel = new Panel();
  panel._render = () => {};
  panel._updateEntityStates = () => {};
  const listeners = new Set();
  let state = "setup_retry";
  let secondState = "loaded";
  const gateways = () => [
    { entry_id: "one", title: "RG5100", state, loaded: state === "loaded" },
    { entry_id: "two", title: "Second", state: secondState, loaded: secondState === "loaded" },
  ];
  const publish = () => { for (const notify of listeners) notify(gateways()); };
  const reads = [];
  panel.hass = {
    language: "zh-Hans",
    connection: {
      async subscribeMessage(notify, message) {
        assert.equal(message.type, "rexense/gateways/subscribe");
        listeners.add(notify);
        queueMicrotask(publish);
        return () => listeners.delete(notify);
      },
    },
    async callWS(message) {
      if (message.type === "rexense/gateways") return gateways();
      assert.deepEqual(message, { type: "rexense/gateway", entry_id: "one", refresh: false });
      reads.push(message);
      if (state !== "loaded") throw { code: "not_ready" };
      return { connected: true, title: "RG5100" };
    },
  };
  panel.connectedCallback();
  await settle();
  assert.equal(panel._entryId, "one");
  assert.ok(!panel._snapshot);

  for (const next of ["setup_in_progress", "setup_retry", "setup_in_progress", "loaded"]) {
    state = next;
    publish();
    await settle();
  }
  assert.equal(panel._snapshot?.connected, true, "open panel must recover without any user action");
  assert.equal(panel._gateways[0].loaded, true);
  assert.equal(panel._error, "");
  secondState = "setup_retry";
  publish();
  await settle();
  assert.equal(reads.length, 1, "unrelated updates must not refetch the selected gateway");

  state = "setup_retry";
  publish();
  await settle();
  assert.ok(!panel._snapshot, "a later unload must clear the previous snapshot");
  panel.disconnectedCallback();
  await settle();
  assert.equal(listeners.size, 0);
});

test("a subscription acknowledged after leaving the panel cannot affect its next visit", async () => {
  const Panel = customElements.get("rexense-panel");
  const panel = new Panel();
  panel._render = () => {};
  panel._updateEntityStates = () => {};
  const watches = [];
  panel.hass = {
    language: "en",
    connection: {
      subscribeMessage(notify) {
        return new Promise((resolve) => watches.push({ notify, resolve }));
      },
    },
  };
  panel.connectedCallback();
  panel.disconnectedCallback();
  panel.connectedCallback();
  const [oldWatch, currentWatch] = watches;
  const closed = [];
  oldWatch.resolve(() => closed.push("old"));
  currentWatch.resolve(() => closed.push("current"));
  const gateway = { entry_id: "current", title: "RG5100", state: "setup_retry", loaded: false };
  currentWatch.notify([gateway]);
  oldWatch.notify([]);
  await settle();
  assert.equal(panel._entryId, "current");
  assert.deepEqual(closed, ["old"]);
  panel.disconnectedCallback();
  await settle();
  assert.deepEqual(closed, ["old", "current"]);
});
