// Gravel graph viewer — talks to gravel-server's HTTP API. Same-origin
// when served from gravel-server itself; falls back to /api/gravel/*
// when mounted behind a host application (e.g. BoingTrace admin).

const API_BASE = (() => {
  // If the host app reverse-proxies us at /api/gravel/, use that.
  // Otherwise default to the server's own /v1.
  return (window.GRAVEL_BASE || "/v1").replace(/\/$/, "");
})();

const PALETTE = [
  "#4cc6e0", "#f0a040", "#90ee82", "#ff7a90", "#b189f8",
  "#7ad6c2", "#f6e879", "#5dabff", "#ff9c5a", "#dcdce6",
];

const state = {
  schema:    null,
  cy:        null,
  byType:    {},          // typeName -> color
  edgeColor: {},          // edgeTypeName -> color
  hiddenTypes: new Set(), // node types currently hidden
};

async function api(path, opts) {
  const res = await fetch(API_BASE + path, opts);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).error || detail; } catch (_) {}
    throw new Error("HTTP " + res.status + ": " + detail);
  }
  return res.json();
}

async function loadSchema() {
  const s = await api("/schema");
  state.schema = s;
  document.getElementById("schema-name").textContent = s.engine.name;

  // Assign colors per node + edge type.
  s.node_types.forEach((nt, i) => {
    state.byType[nt.name] = PALETTE[i % PALETTE.length];
  });
  s.edge_types.forEach((et, i) => {
    state.edgeColor[et.name] = PALETTE[(i + 3) % PALETTE.length];
  });

  // Type and text-field selectors.
  const typeSel = document.getElementById("select-type");
  typeSel.innerHTML = "";
  s.node_types.forEach((nt) => {
    const opt = document.createElement("option");
    opt.value = nt.name; opt.textContent = nt.name;
    typeSel.appendChild(opt);
  });
  populateTextFields();
  typeSel.addEventListener("change", populateTextFields);

  // Legend — rows are clickable to toggle visibility of that type.
  renderLegend();
}

function renderLegend() {
  const legend = document.getElementById("legend");
  legend.innerHTML =
    `<div><strong>Nodes</strong> <span class="muted">(click to hide/show)</span></div>` +
    state.schema.node_types.map((nt) => {
      const hidden = state.hiddenTypes.has(nt.name);
      const opacity = hidden ? 0.35 : 1.0;
      return `<div class="row legend-row" data-type="${nt.name}" style="opacity:${opacity}; cursor:pointer">` +
        `<span class="swatch" style="background:${state.byType[nt.name]}"></span>` +
        `<span>${nt.name}</span>` +
        (hidden ? `<span class="muted small" style="margin-left:auto">hidden</span>` : "") +
        `</div>`;
    }).join("");
  legend.querySelectorAll(".legend-row").forEach((row) => {
    row.addEventListener("click", () => toggleTypeVisibility(row.dataset.type));
  });
}

function toggleTypeVisibility(typeName) {
  if (state.hiddenTypes.has(typeName)) {
    state.hiddenTypes.delete(typeName);
  } else {
    state.hiddenTypes.add(typeName);
  }
  applyVisibility();
  renderLegend();
  updateCount();
}

function applyVisibility() {
  // Style-driven so we can unhide later without re-fetching.
  state.cy.nodes().forEach((n) => {
    const hide = state.hiddenTypes.has(n.data("ty"));
    n.style("display", hide ? "none" : "element");
  });
  // Hide edges whose endpoints are hidden.
  state.cy.edges().forEach((e) => {
    const src = e.source().style("display");
    const tgt = e.target().style("display");
    e.style("display", (src === "none" || tgt === "none") ? "none" : "element");
  });
}

function populateTextFields() {
  const typeName = document.getElementById("select-type").value;
  const nt = state.schema.node_types.find((n) => n.name === typeName);
  const tf = document.getElementById("text-field");
  tf.innerHTML = "";
  if (!nt) return;
  Object.entries(nt.fields).forEach(([fname, fdef]) => {
    if (fdef.kind === "text") {
      const opt = document.createElement("option");
      opt.value = fname; opt.textContent = fname;
      tf.appendChild(opt);
    }
  });
}

async function loadStats() {
  try {
    const s = await api("/stats");
    const parts = Object.entries(s.nodes)
      .filter(([_, n]) => n > 0)
      .map(([k, n]) => `${k}: ${n}`)
      .join(" · ");
    document.getElementById("stats").textContent = parts || "(empty store)";
  } catch (e) {
    document.getElementById("stats").textContent = "stats: " + e.message;
  }
}

function updateCount() {
  const visN = state.cy.nodes().filter((n) => n.style("display") !== "none").length;
  const visE = state.cy.edges().filter((e) => e.style("display") !== "none").length;
  const totN = state.cy.nodes().length;
  const totE = state.cy.edges().length;
  const el = document.getElementById("stats");
  if (el) {
    const base = el.dataset.base || el.textContent;
    if (!el.dataset.base) el.dataset.base = base;
    el.textContent = `${base} · in-graph: ${visN}/${totN} nodes, ${visE}/${totE} edges`;
  }
}

function initCy() {
  state.cy = cytoscape({
    container: document.getElementById("cy"),
    elements: [],
    style: [
      {
        selector: "node",
        style: {
          "background-color": (ele) => state.byType[ele.data("ty")] || "#888",
          "label": "data(label)",
          "color": "#fff",
          "text-outline-color": "#0f1115",
          "text-outline-width": 2,
          "font-size": 11,
          "text-valign": "center",
          "text-halign": "center",
          "border-color": "#0f1115",
          "border-width": 1,
          "width": 36,
          "height": 36,
        },
      },
      {
        selector: "node:selected",
        style: {
          "border-color": "#fff",
          "border-width": 3,
        },
      },
      {
        selector: "edge",
        style: {
          "width": 1.4,
          "line-color": (ele) => state.edgeColor[ele.data("ty")] || "#666",
          "target-arrow-color": (ele) => state.edgeColor[ele.data("ty")] || "#666",
          "target-arrow-shape": "triangle",
          "curve-style": "bezier",
          "label": "data(ty)",
          "font-size": 9,
          "color": "#aab1c0",
          "text-rotation": "autorotate",
          "text-background-color": "#0f1115",
          "text-background-opacity": 0.7,
          "text-background-padding": 2,
        },
      },
    ],
    layout: { name: "cose", animate: false, fit: true, padding: 30 },
  });
  state.cy.on("tap", "node", (evt) => onNodeTap(evt.target));
  state.cy.on("tap", "edge", (evt) => onEdgeTap(evt.target));
  state.cy.on("add remove", () => updateCount());
}

function nodeLabel(rec) {
  const f = rec.fields || {};
  return f.label || f.title || f.name || f.key || ("#" + rec.id);
}

function addNode(rec) {
  const typeName = state.schema.node_types[rec.type_id].name;
  if (state.cy.getElementById("n" + rec.id).length) return;
  state.cy.add({
    group: "nodes",
    data: {
      id: "n" + rec.id,
      ty: typeName,
      label: nodeLabel(rec),
      raw: rec,
    },
  });
}

function addEdge(edge, typeName) {
  if (state.cy.getElementById("e" + edge.id).length) return;
  state.cy.add({
    group: "edges",
    data: {
      id: "e" + edge.id,
      source: "n" + edge.from,
      target: "n" + edge.to,
      ty: typeName,
      raw: edge,
    },
  });
}

function relayout(opts={}) {
  state.cy.layout({ name: opts.name || "cose", animate: false, fit: true, padding: 30 }).run();
}

async function onNodeTap(n) {
  showDetail(n.data("raw"));
  await expandNode(n.data("raw").id);
  relayout();
}

function onEdgeTap(e) {
  const raw = e.data("raw");
  document.getElementById("detail").innerHTML =
    `<div><strong>Edge</strong> ${e.data("ty")}</div>` +
    renderJson(raw);
}

async function expandNode(id) {
  // BFS via /neighbors so the planner's "explicit traversal" limitation
  // doesn't get in the way. Depth-bounded by the user.
  const depth = parseInt(document.getElementById("expand-depth").value, 10) || 1;
  const dir = document.getElementById("expand-dir").value;

  const visited = new Set([id]);
  let frontier = [id];
  for (let d = 0; d < depth; d++) {
    const next = [];
    for (const nid of frontier) {
      const data = await api(`/neighbors/${nid}`);
      if (dir === "out" || dir === "both") {
        for (const [ty, edges] of Object.entries(data.out)) {
          for (const [edge, otherId] of edges) {
            await loadAndAddNode(otherId);
            addEdge(edge, ty);
            if (!visited.has(otherId)) { visited.add(otherId); next.push(otherId); }
          }
        }
      }
      if (dir === "in" || dir === "both") {
        for (const [ty, edges] of Object.entries(data.in)) {
          for (const [edge, otherId] of edges) {
            await loadAndAddNode(otherId);
            addEdge(edge, ty);
            if (!visited.has(otherId)) { visited.add(otherId); next.push(otherId); }
          }
        }
      }
    }
    frontier = next;
    if (!frontier.length) break;
  }
}

async function loadAndAddNode(id) {
  if (state.cy.getElementById("n" + id).length) return;
  const rec = await api(`/node/${id}`);
  addNode(rec);
}

async function getNode(id) {
  return api(`/node/${id}`);
}

function showDetail(rec) {
  const typeName = state.schema.node_types[rec.type_id].name;
  document.getElementById("detail").innerHTML =
    `<div><strong>${typeName}</strong> #${rec.id}</div>` +
    renderJson(rec.fields);
}

function renderJson(obj) {
  if (!obj) return "";
  return Object.entries(obj).map(([k, v]) => {
    let str;
    if (Array.isArray(v) && v.length > 8 && typeof v[0] === "number") {
      str = `[${v.slice(0,4).map(x => x.toFixed(3)).join(", ")}, … (${v.length}d)]`;
    } else if (typeof v === "object" && v !== null) {
      str = JSON.stringify(v);
    } else {
      str = String(v);
    }
    return `<div><span class="key">${k}</span>: ${escapeHtml(str)}</div>`;
  }).join("");
}

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;"}[c]));
}

async function runQuery() {
  const ty = document.getElementById("select-type").value;
  const text = document.getElementById("text-q").value.trim();
  const textField = document.getElementById("text-field").value;
  const whereSrc = document.getElementById("where-input").value.trim();
  const where = whereSrc ? JSON.parse(whereSrc) : {};

  const query = { select: ty, where };
  if (text && textField) query.text = { field: textField, q: text };
  query.limit = 30;

  const r = await api("/query", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(query),
  });

  state.cy.elements().remove();
  for (const h of r.hits) {
    addNode(h.node);
  }
  // Auto-expand one hop on every result so the graph isn't all islands.
  document.getElementById("expand-depth").value = "1";
  for (const h of r.hits.slice(0, 10)) {
    try { await expandNode(h.node.id); } catch (_) {}
  }
  relayout({ name: "cose" });
}

document.getElementById("run").addEventListener("click", () => {
  runQuery().catch((e) => {
    document.getElementById("detail").textContent = e.message;
  });
});
document.getElementById("clear").addEventListener("click", () => {
  state.cy.elements().remove();
  updateCount();
});

// ---- trim controls ----

document.getElementById("remove-selected").addEventListener("click", () => {
  const sel = state.cy.$(":selected");
  if (!sel.length) {
    document.getElementById("detail").textContent = "Nothing selected. Click a node first.";
    return;
  }
  sel.remove();          // removes the nodes AND their incident edges
  updateCount();
});

document.getElementById("remove-type").addEventListener("click", () => {
  const sel = state.cy.$("node:selected");
  if (!sel.length) {
    document.getElementById("detail").textContent = "Select a node of the type you want to drop.";
    return;
  }
  const types = new Set(sel.map((n) => n.data("ty")));
  state.cy.nodes().filter((n) => types.has(n.data("ty"))).remove();
  updateCount();
});

document.getElementById("isolate").addEventListener("click", () => {
  const sel = state.cy.$("node:selected");
  if (!sel.length) {
    document.getElementById("detail").textContent = "Select one or more nodes first.";
    return;
  }
  const keep = sel.union(sel.connectedEdges()).union(sel.neighborhood());
  state.cy.elements().difference(keep).remove();
  updateCount();
});

document.getElementById("unhide-all").addEventListener("click", () => {
  state.hiddenTypes.clear();
  applyVisibility();
  renderLegend();
  updateCount();
});

// Delete key removes the selection (same as the Remove selected button).
document.addEventListener("keydown", (e) => {
  const target = e.target;
  const tag = (target && target.tagName) || "";
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
  if (e.key === "Delete" || e.key === "Backspace") {
    const sel = state.cy.$(":selected");
    if (sel.length) {
      sel.remove();
      updateCount();
      e.preventDefault();
    }
  }
});

(async () => {
  initCy();
  await loadSchema();
  await loadStats();
})().catch((e) => {
  document.getElementById("detail").textContent = "init failed: " + e.message;
});
