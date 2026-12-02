import assert from "node:assert/strict";
import test from "node:test";
import {
  deviceState,
  filterDevices,
} from "../custom_components/rexense/frontend/devices.js";
import {
  escapeHtml,
  graphSvg,
  layoutGraph,
  linkQuality,
} from "../custom_components/rexense/frontend/topology.js";
import {
  translator,
  translationKeys,
} from "../custom_components/rexense/frontend/strings.js";

test("topology layout retains cycles and disconnected nodes without inventing links", () => {
  const graph = {
    nodes: ["COO", "R1", "R2", "orphan"].map((id) => ({
      id,
      name: id,
      type: id === "COO" ? "coordinator" : "router",
    })),
    links: [
      { source: "COO", target: "R1" },
      { source: "R1", target: "R2" },
      { source: "R2", target: "R1" },
    ],
  };
  const result = layoutGraph(graph);
  assert.equal(result.nodes.length, 4);
  assert.deepEqual(result.links, graph.links);
  assert.ok(
    result.nodes.every(
      (node) => Number.isFinite(node.x) && Number.isFinite(node.y),
    ),
  );
  assert.equal(
    result.links.filter((link) => link.target === "orphan").length,
    0,
  );
});

test("reported zero or missing metrics do not become good signal quality", () => {
  assert.equal(linkQuality({ lqi: 0 }), "unknown");
  assert.equal(linkQuality({}), "unknown");
  assert.equal(linkQuality({ lqi: 230 }), "excellent");
  assert.equal(linkQuality({ lqi: 150 }), "good");
  assert.equal(linkQuality({ lqi: 70 }), "poor");
  assert.equal(linkQuality({ in_cost: 1, out_cost: 7 }), "unknown");
});

test("gateway-supplied node labels cannot inject SVG or HTML", () => {
  const payload = '<img src=x onerror="window.attacked=true">';
  const svg = graphSvg(
    {
      nodes: [{ id: 'node" onclick="attack()', name: payload, type: "router" }],
      links: [],
    },
    translator("en"),
    true,
  );
  assert.equal(svg.includes("<img"), false);
  assert.equal(svg.includes('data-node="node" onclick='), false);
  assert.ok(svg.includes("&lt;img"));
  assert.equal(escapeHtml("A&B"), "A&amp;B");
});

test("Chinese and English management labels have matching coverage", () => {
  const keys = translationKeys();
  assert.deepEqual(keys.zh.sort(), keys.en.sort());
  assert.equal(
    translator("zh-Hans")("remaining", { seconds: 60 }),
    "剩余 60 秒",
  );
  assert.equal(
    translator("en")("remaining", { seconds: 60 }),
    "60 seconds remaining",
  );
});

test("missing coordinator membership is visible and never presented as a radio measurement", () => {
  const graph = {
    nodes: [
      { id: "COO", name: "Gateway", type: "coordinator" },
      { id: "router", name: "Router", type: "router" },
    ],
    links: [{ source: "COO", target: "router", kind: "membership" }],
  };
  const svg = graphSvg(graph, translator("en"), false);
  assert.ok(svg.includes('class="edge unknown membership"'));
  assert.ok(svg.includes("Gateway membership"));
  assert.ok(svg.includes("physical parent link was not reported"));
  assert.equal(svg.includes("LQI"), false);
  assert.equal((svg.match(/<g class="edge /g) || []).length, 1);
});

const devices = [
  {
    mac: "1122334455667788",
    name: "Desk",
    model: "Lamp",
    state: "online",
    area: "Office",
    endpoints: [{ lalias: "Reading light", type: "light" }],
    entities: [{ name: "Brightness", entity_id: "light.desk" }],
  },
  {
    mac: "AABBCCDDEEFF0011",
    name: "Hall router",
    model: "RCP",
    state: "offline",
    endpoints: [],
    entities: [],
  },
  {
    mac: "AABBCCDDEEFF0022",
    name: "Unknown node",
    state: "unknown",
    endpoints: [],
    entities: [],
  },
];

test("all subdevices includes offline nodes without logical endpoints or entities", () => {
  assert.deepEqual(filterDevices(devices, "", "all", true), devices);
  assert.deepEqual(
    filterDevices(devices, "", "no_entities", true),
    devices.slice(1),
  );
  assert.deepEqual(filterDevices(devices, "", "unknown", true), [devices[2]]);
});

test("device search matches normalized addresses, areas, endpoints and entities", () => {
  assert.deepEqual(filterDevices(devices, "11:22:33:44", "all", true), [
    devices[0],
  ]);
  assert.deepEqual(filterDevices(devices, "Office", "all", true), [devices[0]]);
  assert.deepEqual(filterDevices(devices, "reading", "all", true), [
    devices[0],
  ]);
  assert.deepEqual(filterDevices(devices, "light.desk", "all", true), [
    devices[0],
  ]);
  assert.deepEqual(filterDevices(devices, "Hall", "online", true), []);
});

test("a disconnected gateway makes cached online devices unavailable", () => {
  assert.equal(deviceState(devices[0], false), "unavailable");
  assert.deepEqual(filterDevices(devices, "", "online", false), []);
  assert.deepEqual(filterDevices(devices, "", "offline", false), devices);
});
