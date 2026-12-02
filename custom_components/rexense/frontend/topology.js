export function escapeHtml(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (character) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        character
      ],
  );
}

export function linkQuality(link) {
  if (
    typeof link.lqi === "number" &&
    Number.isFinite(link.lqi) &&
    link.lqi > 0
  ) {
    return link.lqi >= 200 ? "excellent" : link.lqi >= 120 ? "good" : "poor";
  }
  const costs = [link.in_cost, link.out_cost].filter(
    (value) => typeof value === "number" && Number.isFinite(value),
  );
  if (!costs.length) return "unknown";
  const worst = Math.max(...costs);
  return worst >= 1 && worst <= 2
    ? "excellent"
    : worst <= 4 && worst >= 3
      ? "good"
      : worst <= 6 && worst >= 5
        ? "poor"
        : "unknown";
}

export function layoutGraph(graph, horizontal = true) {
  const nodes = graph.nodes.map((node) => ({ ...node }));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const children = new Map(nodes.map((node) => [node.id, []]));
  const incoming = new Set();
  const links = graph.links.filter(
    (link) => byId.has(link.source) && byId.has(link.target),
  );
  for (const link of links) {
    children.get(link.source).push(link.target);
    incoming.add(link.target);
  }
  const roots = nodes.filter((node) =>
    ["orchestrator", "coordinator"].includes(node.type),
  );
  roots.push(
    ...nodes.filter((node) => !incoming.has(node.id) && !roots.includes(node)),
  );
  roots.push(...nodes.filter((node) => !roots.includes(node)));
  const depths = new Map();
  for (const root of roots) {
    if (depths.has(root.id)) continue;
    depths.set(root.id, depths.size ? 1 : 0);
    const queue = [root.id];
    for (let index = 0; index < queue.length; index += 1) {
      for (const child of children.get(queue[index])) {
        if (!depths.has(child)) {
          depths.set(child, depths.get(queue[index]) + 1);
          queue.push(child);
        }
      }
    }
  }
  const levels = new Map();
  for (const node of nodes) {
    const depth = depths.get(node.id);
    if (!levels.has(depth)) levels.set(depth, []);
    levels.get(depth).push(node);
  }
  let outerRadius = 0;
  for (const [depth, level] of [...levels.entries()].sort(
    (a, b) => a[0] - b[0],
  )) {
    const radius =
      depth === 0
        ? 0
        : Math.max(outerRadius + 150, (level.length * 30) / Math.PI);
    outerRadius = radius;
    for (const [index, node] of level.entries()) {
      const start = horizontal && level.length === 2 ? 0 : -Math.PI / 2;
      const angle = start + (index * Math.PI * 2) / level.length;
      node.x = Math.cos(angle) * radius;
      node.y = Math.sin(angle) * radius;
    }
  }
  return { nodes, links, size: Math.max(500, outerRadius * 2 + 220) };
}

export function graphSvg(
  graph,
  translate,
  showQuality,
  viewport = { width: 900, height: 520 },
) {
  const layout = layoutGraph(graph, viewport.width >= 600);
  const xs = [0, ...layout.nodes.map((node) => node.x)];
  const ys = [0, ...layout.nodes.map((node) => node.y)];
  const width = Math.max(440, Math.max(...xs) - Math.min(...xs) + 240);
  const height = Math.max(300, Math.max(...ys) - Math.min(...ys) + 180);
  const left = (Math.min(...xs) + Math.max(...xs) - width) / 2;
  const top = (Math.min(...ys) + Math.max(...ys) - height) / 2;
  const scale = Math.max(
    width / Math.max(240, viewport.width),
    height / Math.max(240, viewport.height),
  );
  const byId = new Map(layout.nodes.map((node) => [node.id, node]));
  const lines = layout.links
    .map((link) => {
      const source = byId.get(link.source);
      const target = byId.get(link.target);
      const distance =
        Math.hypot(target.x - source.x, target.y - source.y) || 1;
      const dx = (target.x - source.x) / distance;
      const dy = (target.y - source.y) / distance;
      const tone = linkQuality(link);
      const labelOffsetY = Math.abs(dy) > Math.abs(dx) ? 16 : -8;
      const label =
        link.kind === "membership"
          ? translate("membership")
          : link.kind === "ethernet"
            ? translate("ethernet")
            : link.lqi == null
              ? "—"
              : `LQI ${link.lqi}`;
      const title =
        link.kind === "membership"
          ? `${source.name} → ${target.name}: ${translate("membershipHelp")}`
          : `${source.name} → ${target.name}: ${label}, ${translate("inCost")} ${link.in_cost ?? "—"}, ${translate("outCost")} ${link.out_cost ?? "—"}`;
      return `<g class="edge ${tone} ${escapeHtml(link.kind)}"><title>${escapeHtml(title)}</title><path d="M ${source.x + dx * 20 * scale} ${source.y + dy * 20 * scale} L ${target.x - dx * 24 * scale} ${target.y - dy * 24 * scale}" marker-end="url(#rexense-arrow)"/>${showQuality || link.kind === "membership" ? `<text class="link-label" style="font-size:${12 * scale}px" x="${(source.x + target.x) / 2 + 8 * scale}" y="${(source.y + target.y) / 2 + labelOffsetY * scale}">${escapeHtml(label)}</text>` : ""}</g>`;
    })
    .join("");
  const circles = layout.nodes
    .map((node) => {
      const initial =
        {
          coordinator: "C",
          orchestrator: "O",
          aggregator: "G",
          router: "R",
          ed: "E",
          sed: "S",
        }[node.type] || "?";
      const name = String(node.name || node.id);
      const label = name.length > 23 ? `${name.slice(0, 21)}…` : name;
      return `<g class="node ${escapeHtml(node.type)}" role="button" tabindex="0" data-node="${escapeHtml(node.id)}" aria-label="${escapeHtml(`${name}, ${translate(node.type)}`)}" transform="translate(${node.x},${node.y})"><title>${escapeHtml(`${name} · ${node.id}`)}</title><circle r="${18 * scale}"/><text class="node-symbol" style="font-size:${13 * scale}px" text-anchor="middle" dominant-baseline="central" aria-hidden="true">${initial}</text><text class="node-label" style="font-size:${13 * scale}px" y="${39 * scale}" text-anchor="middle">${escapeHtml(label)}</text></g>`;
    })
    .join("");
  return `<svg viewBox="${left} ${top} ${width} ${height}" role="group" aria-label="${escapeHtml(translate("graphLabel"))}"><defs><marker id="rexense-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="context-stroke"/></marker></defs>${lines}${circles}</svg>`;
}
