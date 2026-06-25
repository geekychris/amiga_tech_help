/* viewer/graph-tab.js
 *
 * User-facing knowledge-graph sidebar tab. Hits the read-only Gravel
 * proxy at /api/gravel/v1/*. No mutations, no admin gate.
 *
 *   AmigaGraph.init({
 *     root: document.getElementById('tab-graph'),
 *     modelCode: 'A2000',                          // optional scope
 *     panInCurrentView: (refdes) => {...},         // optional
 *   });
 *
 * UX:
 *   - One search box. Free text → text query against the picked type's
 *     `label`/`description`/`text` field (auto-detected from schema).
 *   - Type dropdown picks which node type to search. Defaults to
 *     Symptom (the most useful for user diagnostics).
 *   - Optional "scope to model" toggle scopes to the currently-open
 *     board's model when the type has a `models` tag field.
 *   - Each hit expands inline to show its 1-hop neighbours, grouped
 *     by edge type. Clicking any reachable Chip / RefdesSlot tries
 *     `panInCurrentView` so the part lights up on the board.
 */
window.AmigaGraph = (function () {
  'use strict';

  const BASE = '/api/gravel/v1';
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g,
    c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]);

  // -------- HTTP --------

  async function api(path, opts) {
    const r = await fetch(BASE + path, opts);
    if (!r.ok) {
      let msg = r.statusText;
      try { msg = (await r.json()).error || msg; } catch (_) {}
      throw new Error(`HTTP ${r.status}: ${msg}`);
    }
    return r.json();
  }

  // -------- init --------

  function init(opts) {
    const { root, modelCode, panInCurrentView } = opts || {};
    if (!root) return;
    root.innerHTML = `
      <h2>Knowledge graph</h2>
      <p class="placeholder" style="font-size:12px;">
        Search the structured graph behind BoingTrace — chips, refdes
        slots, symptoms, tests, replacements, and the documents that
        mention them. Each hit can expand to show its neighbours.
      </p>
      <form id="g-form" class="lookup-form" style="display:flex; flex-direction:column; gap:6px;">
        <input id="g-q" placeholder='e.g. "green screen battery"' autocomplete="off">
        <div style="display:flex; gap:6px; align-items:center;">
          <select id="g-type" style="flex:1;"></select>
          <label style="font-size:12px; color:#888; white-space:nowrap;">
            <input type="checkbox" id="g-scope" checked>
            scope to ${modelCode || 'this board'}
          </label>
        </div>
        <button type="submit">Search</button>
      </form>
      <div id="g-status" class="placeholder" style="font-size:12px; margin-top:8px;"></div>
      <div id="g-results" style="margin-top:6px;"></div>
      <p style="font-size:11px; color:#666; margin-top:12px;">
        Powered by Gravel. Visual graph view is admin-only at
        <a href="./admin-graph.html" style="color:#6cf;">/viewer/admin-graph.html</a>.
      </p>
    `;

    const qInput  = root.querySelector('#g-q');
    const tSelect = root.querySelector('#g-type');
    const scope   = root.querySelector('#g-scope');
    const status  = root.querySelector('#g-status');
    const results = root.querySelector('#g-results');

    // Cache the schema once.
    let schema = null;
    const schemaP = api('/schema').then((s) => { schema = s; }).catch((e) => {
      status.textContent = 'graph unavailable: ' + e.message;
    });

    // Populate type dropdown when schema arrives. Bias toward the
    // types a regular user actually wants to search.
    const TYPE_ORDER = ['Symptom','Chip','Document','Test','Replacement',
                        'Event','Model','RefdesSlot','Net'];
    schemaP.then(() => {
      if (!schema) return;
      tSelect.innerHTML = '';
      const types = [...schema.node_types].sort((a, b) => {
        const ai = TYPE_ORDER.indexOf(a.name);
        const bi = TYPE_ORDER.indexOf(b.name);
        return (ai < 0 ? 99 : ai) - (bi < 0 ? 99 : bi);
      });
      for (const nt of types) {
        const opt = document.createElement('option');
        opt.value = nt.name; opt.textContent = nt.name;
        tSelect.appendChild(opt);
      }
      tSelect.value = 'Symptom';
    });

    root.querySelector('#g-form').addEventListener('submit', (e) => {
      e.preventDefault();
      runSearch().catch((err) => {
        status.textContent = 'error: ' + err.message;
      });
    });

    async function runSearch() {
      results.innerHTML = '';
      status.textContent = 'searching…';
      const q     = qInput.value.trim();
      const ty    = tSelect.value;
      const useSc = scope.checked && modelCode;
      const nt    = schema.node_types.find((n) => n.name === ty);
      if (!nt) { status.textContent = 'unknown type'; return; }

      const textField = pickTextField(nt);
      const query = { select: ty, limit: 12 };
      if (q && textField) query.text = { field: textField, q };

      // Scope to model when the chosen type has a `models` tag field.
      if (useSc && nt.fields.models) {
        query.where = { 'models.contains': modelCode };
      } else if (useSc && ty === 'Model') {
        query.where = { 'key': modelCode };
      }
      // If there's nothing to score by AND no filter, fall back to a
      // type-wide listing capped at 50.
      if (!query.text && !query.where) {
        query.limit = 50;
      }

      const r = await api('/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(query),
      });
      status.textContent = `${r.hits.length} hit${r.hits.length === 1 ? '' : 's'}`;
      renderHits(r.hits);
    }

    function renderHits(hits) {
      results.innerHTML = '';
      if (!hits.length) {
        results.innerHTML = '<div class="placeholder">no matches</div>';
        return;
      }
      for (const h of hits) {
        appendNodeCard(h.node, { score: h.score });
      }
    }

    // Track which node IDs are already rendered so we don't duplicate
    // when the user clicks a neighbour that's already shown.
    const cardsByNodeId = new Map();

    function appendNodeCard(node, opts) {
      opts = opts || {};
      const id = node.id;
      if (cardsByNodeId.has(id)) {
        const existing = cardsByNodeId.get(id);
        flashHighlight(existing);
        existing.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        return existing;
      }
      const card = renderNodeCard(node, opts);
      cardsByNodeId.set(id, card);
      results.appendChild(card);
      if (opts.scroll) {
        card.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        flashHighlight(card);
      }
      return card;
    }

    function flashHighlight(el) {
      const prev = el.style.boxShadow;
      el.style.boxShadow = '0 0 0 2px #4cc6e0';
      setTimeout(() => { el.style.boxShadow = prev; }, 700);
    }

    function renderNodeCard(node, opts) {
      opts = opts || {};
      const card = document.createElement('div');
      card.className = 'g-card';
      card.style.cssText = 'border:1px solid #2a2a2a; border-radius:4px; padding:8px; margin-bottom:6px; background:#161821; transition: box-shadow 0.3s;';
      const ty = schema.node_types[node.type_id].name;
      const f = node.fields;
      const title = f.label || f.title || f.name || f.key || ('#' + node.id);
      const subtitle = ty + ' · ' + (f.key || '');
      const score = (typeof opts.score === 'number') ? opts.score.toFixed(2) : '';
      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:baseline;">
          <strong style="color:#cdd;">${esc(title)}</strong>
          <span style="font-size:11px; color:#666;">${esc(score)}</span>
        </div>
        <div style="font-size:11px; color:#888; margin-top:2px;">${esc(subtitle)}</div>
        ${f.description ? `<div style="font-size:12px; color:#aaa; margin-top:6px;">${esc(stripText(f.description, 280))}</div>` : ''}
        ${f.text ? `<div style="font-size:12px; color:#aaa; margin-top:6px;">${esc(stripText(f.text, 280))}</div>` : ''}
        <div style="display:flex; gap:6px; margin-top:8px; flex-wrap:wrap;">
          <button class="g-expand" style="font-size:11px;">show neighbours</button>
          ${ty === 'RefdesSlot' && f.refdes && panInCurrentView ?
            `<button class="g-pan" data-refdes="${esc(f.refdes)}" style="font-size:11px;">📍 on board</button>` : ''}
          <button class="g-remove" style="font-size:11px; margin-left:auto;" title="remove this card">✕</button>
        </div>
        <div class="g-nb" style="margin-top:8px; display:none;"></div>
      `;
      const nbBox  = card.querySelector('.g-nb');
      const expand = card.querySelector('.g-expand');
      expand.addEventListener('click', async () => {
        if (nbBox.style.display === 'block') {
          nbBox.style.display = 'none';
          expand.textContent = 'show neighbours';
          return;
        }
        expand.textContent = 'loading…';
        try {
          const nb = await api(`/neighbors/${node.id}`);
          nbBox.innerHTML = renderNeighbours(nb);
          nbBox.style.display = 'block';
          expand.textContent = 'hide neighbours';
          // Resolve the #id placeholders inside THIS block to labels,
          // and wire every entry to expand-on-click.
          await resolveOthers(nbBox);
        } catch (err) {
          nbBox.innerHTML = `<div class="placeholder">error: ${esc(err.message)}</div>`;
          nbBox.style.display = 'block';
          expand.textContent = 'show neighbours';
        }
      });
      const panBtn = card.querySelector('.g-pan');
      if (panBtn) {
        panBtn.addEventListener('click', () => {
          panInCurrentView(panBtn.dataset.refdes);
        });
      }
      card.querySelector('.g-remove').addEventListener('click', () => {
        cardsByNodeId.delete(node.id);
        card.remove();
      });
      return card;
    }

    function renderNeighbours(nb) {
      const rows = [];
      const out = nb.out || {}, ins = nb.in || {};
      const keys = new Set([...Object.keys(out), ...Object.keys(ins)]);
      if (!keys.size) {
        return '<div class="placeholder" style="font-size:12px;">no neighbours</div>';
      }
      for (const edgeTy of keys) {
        const segs = [];
        for (const [edge, otherId] of (out[edgeTy] || [])) {
          segs.push(`<span class="g-other" data-id="${otherId}" data-dir="out" title="click to expand" style="cursor:pointer; color:#9cf;">→ #${otherId}</span>`);
        }
        for (const [edge, otherId] of (ins[edgeTy] || [])) {
          segs.push(`<span class="g-other" data-id="${otherId}" data-dir="in"  title="click to expand" style="cursor:pointer; color:#9cf;">← #${otherId}</span>`);
        }
        rows.push(`<div style="font-size:12px; margin-bottom:4px;"><span style="color:#888;">${esc(edgeTy)}:</span> ${segs.join(', ')}</div>`);
      }
      return rows.join('');
    }

    // Resolve `#<id>` placeholders inside a freshly-rendered
    // neighbours block to (label, type), and wire every span so a
    // click appends that node as its own card.
    async function resolveOthers(root) {
      root = root || results;
      const seen = new Map(); // id -> {display, node}
      const spans = root.querySelectorAll('.g-other');
      for (const span of spans) {
        const id = parseInt(span.dataset.id, 10);
        let info = seen.get(id);
        if (!info) {
          try {
            const n = await api(`/node/${id}`);
            const f = n.fields || {};
            const label = f.label || f.title || f.name || f.key || ('#' + id);
            const ty = schema.node_types[n.type_id].name;
            info = { node: n, display: `${label} (${ty})` };
            seen.set(id, info);
          } catch (_) {
            continue;
          }
        }
        const dir = span.dataset.dir === 'in' ? '← ' : '→ ';
        span.textContent = dir + info.display;
        span.addEventListener('click', () => {
          appendNodeCard(info.node, { scroll: true });
        });
      }
    }
  }

  function pickTextField(nt) {
    // Prefer description, then text, then title, then label.
    const prefs = ['description','text','title','label'];
    for (const p of prefs) {
      if (nt.fields[p] && nt.fields[p].kind === 'text') return p;
    }
    // Last resort: any text field.
    for (const [name, f] of Object.entries(nt.fields)) {
      if (f.kind === 'text') return name;
    }
    return null;
  }

  function stripText(s, max) {
    s = String(s || '').replace(/\s+/g, ' ').trim();
    return s.length > max ? s.slice(0, max - 1) + '…' : s;
  }

  return { init };
})();
