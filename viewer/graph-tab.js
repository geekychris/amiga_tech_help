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
        results.appendChild(renderHitCard(h));
      }
    }

    function renderHitCard(h) {
      const card = document.createElement('div');
      card.className = 'g-card';
      card.style.cssText = 'border:1px solid #2a2a2a; border-radius:4px; padding:8px; margin-bottom:6px; background:#161821;';
      const ty = schema.node_types[h.node.type_id].name;
      const f = h.node.fields;
      const title = f.label || f.title || f.name || f.key || ('#' + h.node.id);
      const subtitle = ty + ' · ' + (f.key || '');
      const score = (typeof h.score === 'number') ? h.score.toFixed(2) : '';
      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:baseline;">
          <strong style="color:#cdd;">${esc(title)}</strong>
          <span style="font-size:11px; color:#666;">${esc(score)}</span>
        </div>
        <div style="font-size:11px; color:#888; margin-top:2px;">${esc(subtitle)}</div>
        ${f.description ? `<div style="font-size:12px; color:#aaa; margin-top:6px;">${esc(stripText(f.description, 280))}</div>` : ''}
        ${f.text ? `<div style="font-size:12px; color:#aaa; margin-top:6px;">${esc(stripText(f.text, 280))}</div>` : ''}
        <div style="display:flex; gap:6px; margin-top:8px;">
          <button class="g-expand" style="font-size:11px;">show neighbours</button>
          ${ty === 'RefdesSlot' && f.refdes && panInCurrentView ?
            `<button class="g-pan" data-refdes="${esc(f.refdes)}" style="font-size:11px;">📍 on board</button>` : ''}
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
          const nb = await api(`/neighbors/${h.node.id}`);
          nbBox.innerHTML = renderNeighbours(nb);
          nbBox.style.display = 'block';
          expand.textContent = 'hide neighbours';
          // Wire up jump buttons inside the neighbours block.
          nbBox.querySelectorAll('.g-pan').forEach((btn) => {
            btn.addEventListener('click', () => {
              if (panInCurrentView) panInCurrentView(btn.dataset.refdes);
            });
          });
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
      return card;
    }

    function renderNeighbours(nb) {
      const rows = [];
      const both = { ...nb.out };
      for (const [k, v] of Object.entries(nb.in)) {
        if (!both[k]) both[k] = [];
        both[k] = [...both[k], ...v];
      }
      if (!Object.keys(both).length) {
        return '<div class="placeholder" style="font-size:12px;">no neighbours</div>';
      }
      for (const [edgeTy, edges] of Object.entries(both)) {
        const items = edges.map(([edge, otherId]) => {
          // We don't have the other node's payload here; mark it for
          // an on-click lookup.
          return `<span class="g-other" data-id="${otherId}" style="cursor:pointer; color:#9cf;">#${otherId}</span>`;
        }).join(', ');
        rows.push(`<div style="font-size:12px; margin-bottom:4px;"><span style="color:#888;">${esc(edgeTy)}:</span> ${items}</div>`);
      }
      // Replace #ids with labels once we've resolved them.
      const html = rows.join('');
      // Async: resolve each #id to a label via /node/:id, then patch.
      setTimeout(() => resolveOthers(), 0);
      return html;
    }

    async function resolveOthers() {
      const seen = new Map();
      const spans = results.querySelectorAll('.g-other');
      for (const span of spans) {
        const id = span.dataset.id;
        if (seen.has(id)) {
          span.textContent = seen.get(id);
          continue;
        }
        try {
          const n = await api(`/node/${id}`);
          const f = n.fields || {};
          const label = f.label || f.title || f.name || f.key || ('#' + id);
          const ty = schema.node_types[n.type_id].name;
          const display = `${label} (${ty})`;
          seen.set(id, display);
          span.textContent = display;
          if (ty === 'RefdesSlot' && f.refdes) {
            span.title = 'click to pan on board';
            span.classList.add('g-pan');
            span.dataset.refdes = f.refdes;
            span.addEventListener('click', () => {
              if (panInCurrentView) panInCurrentView(f.refdes);
            });
          }
        } catch (_) {
          /* leave the #id alone */
        }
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
