/* viewer/filter-tab.js
 *
 * Parametric filter panel. Shared by board.html, board-svg.html,
 * board-netscope.html.
 *
 *   AmigaFilter.init({
 *     root: document.getElementById('tab-filter'),  // container
 *     modelCode: 'A4000',                            // optional scope default
 *     panInCurrentView: (refdes) => {...},           // callback for pill click
 *   });
 *
 * Renders:
 *   - Multi-field filter form (refdes, chip, model, FTS, char range, sort)
 *   - Live facets in a right column (refdes/chip/model counts that the
 *     current filter set narrows down to — click to AND-in)
 *   - Sortable results table (title / heading / chars / score)
 *   - "Export CSV" + paging
 */
window.AmigaFilter = (function () {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]);

  function init(opts) {
    const { root, modelCode, panInCurrentView } = opts;
    root.innerHTML = `
      <h2>Parametric filter</h2>
      <p style="color:#888; font-size:11px; margin-top:0;">
        AND across fields, OR within each field (use commas). No LLM —
        deterministic SQL over the corpus index.
      </p>
      <form id="flt-form" class="flt-form" autocomplete="off">
        <label>Refdes:
          <input id="flt-refdes" placeholder="U175, U176, …">
        </label>
        <label>Chip:
          <input id="flt-chip" placeholder="Paula, Lisa, …">
        </label>
        <label>Model:
          <input id="flt-model" placeholder="A4000, A1200, …" value="${esc(modelCode || '')}">
        </label>
        <label>Text (FTS5):
          <input id="flt-q" placeholder='"green screen" OR battery'>
        </label>
        <div class="flt-row">
          <label>Min chars: <input type="number" id="flt-min" min="0" style="width:80px;"></label>
          <label>Max chars: <input type="number" id="flt-max" min="0" style="width:80px;"></label>
          <label>Sort:
            <select id="flt-sort">
              <option value="score">relevance</option>
              <option value="chars">length</option>
              <option value="title">title</option>
              <option value="recent">id (recent)</option>
            </select>
          </label>
        </div>
        <div class="flt-row" style="justify-content:flex-end;">
          <button type="reset" id="flt-reset">Reset</button>
          <button type="submit" id="flt-run">Apply</button>
          <button type="button" id="flt-csv" title="Export current results as CSV">Export CSV</button>
        </div>
      </form>
      <div class="flt-status" id="flt-status">Set any filter and Apply.</div>
      <h2>Facets (within current filter)</h2>
      <div id="flt-facets" class="flt-facets placeholder">none yet</div>
      <h2>Results</h2>
      <div id="flt-results" class="flt-results placeholder">no query yet.</div>
    `;

    const form    = root.querySelector('#flt-form');
    const status  = root.querySelector('#flt-status');
    const facets  = root.querySelector('#flt-facets');
    const results = root.querySelector('#flt-results');

    let lastData = null;
    let offset   = 0;
    const LIMIT  = 50;

    form.addEventListener('submit', (e) => { e.preventDefault(); offset = 0; run(); });
    form.addEventListener('reset',  (e) => {
      e.preventDefault();
      ['flt-refdes','flt-chip','flt-q','flt-min','flt-max'].forEach(id =>
        root.querySelector('#'+id).value = '');
      root.querySelector('#flt-model').value = modelCode || '';
      root.querySelector('#flt-sort').value = 'score';
      offset = 0;
      lastData = null;
      results.className = 'flt-results placeholder';
      results.textContent = 'no query yet.';
      facets.className = 'flt-facets placeholder';
      facets.textContent = 'none yet';
      status.textContent = 'Set any filter and Apply.';
    });
    root.querySelector('#flt-csv').addEventListener('click', () => exportCSV());

    async function run() {
      const params = readForm();
      const url = new URL('/api/filter', location.origin);
      for (const [k, v] of Object.entries(params)) {
        if (v == null || v === '') continue;
        url.searchParams.set(k, v);
      }
      url.searchParams.set('offset', offset);
      url.searchParams.set('limit',  LIMIT);
      status.textContent = 'filtering…';
      results.className = 'flt-results placeholder';
      results.textContent = '…';
      try {
        const r = await fetch(url);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        lastData = await r.json();
      } catch (e) {
        results.className = 'flt-results placeholder';
        results.textContent = 'filter error: ' + e.message;
        return;
      }
      renderResults();
      renderFacets();
    }

    function readForm() {
      return {
        refdes:    val('flt-refdes'),
        chip:      val('flt-chip'),
        model:     val('flt-model'),
        q:         val('flt-q'),
        min_chars: val('flt-min'),
        max_chars: val('flt-max'),
        sort:      val('flt-sort'),
      };
    }
    function val(id) { return root.querySelector('#'+id).value.trim() || null; }

    function renderResults() {
      const d = lastData; if (!d) return;
      const total = d.total, count = d.count;
      status.innerHTML = `Showing <b>${offset+1}-${offset+count}</b> of <b>${total}</b>`;
      if (!count) {
        results.className = 'flt-results placeholder';
        results.textContent = 'no matches.';
        return;
      }
      results.className = 'flt-results';
      const rows = d.results.map(r => {
        const refdesPills = (r.refdes || []).slice(0, 4).map(p =>
          window.AmigaJumpMenu
            ? AmigaJumpMenu.pillHTML({ kind: 'refdes', value: p.refdes, count: p.cnt })
            : `<span class="rd">${esc(p.refdes)}<small>${p.cnt}×</small></span>`
        ).join('');
        return `<tr>
          <td><a href="${esc(r.source_url)}" target="_blank">${esc(r.title || '(untitled)')}</a></td>
          <td>${esc(r.heading || '—')}</td>
          <td style="text-align:right;">${r.char_count}</td>
          <td style="text-align:right;">${r.score}</td>
          <td>${refdesPills}</td>
        </tr>`;
      }).join('');
      // Pagination — Prev / Next with appropriate enabled state.
      const prevDisabled = offset === 0;
      const nextDisabled = offset + count >= total;
      results.innerHTML = `
        <table class="flt-table">
          <thead>
            <tr>
              <th>Title</th><th>Section heading</th>
              <th style="text-align:right;">chars</th>
              <th style="text-align:right;">score</th>
              <th>Refdes</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
        <div class="flt-page">
          <button id="flt-prev" ${prevDisabled?'disabled':''}>← Prev</button>
          <span style="color:#888;">offset ${offset} / total ${total}</span>
          <button id="flt-next" ${nextDisabled?'disabled':''}>Next →</button>
        </div>
      `;
      results.querySelector('#flt-prev').addEventListener('click', () => { offset = Math.max(0, offset - LIMIT); run(); });
      results.querySelector('#flt-next').addEventListener('click', () => { offset += LIMIT; run(); });
      if (window.AmigaJumpMenu) {
        AmigaJumpMenu.bindIn(results, {
          currentBoardDir: opts.currentBoardDir,
          modelCode: opts.modelCode,
          viewerKind: opts.viewerKind || 'kicanvas',
          chipMap: opts.chipMap || {},
          panInCurrentView,
        });
      }
    }

    function renderFacets() {
      const d = lastData; if (!d) return;
      const f = d.facets || {};
      if (!(f.refdes?.length || f.chips?.length || f.models?.length)) {
        facets.className = 'flt-facets placeholder';
        facets.textContent = 'no facets — try widening the filter.';
        return;
      }
      facets.className = 'flt-facets';
      const block = (label, items, kind) => {
        if (!items?.length) return '';
        const pills = items.map(it => {
          const v = it.refdes || it.chip || it.model;
          return `<button type="button" class="flt-facet" data-kind="${kind}" data-val="${esc(v)}">
                    ${esc(v)} <small>${it.n}</small>
                  </button>`;
        }).join('');
        return `<div class="flt-facet-group"><b>${label}</b>${pills}</div>`;
      };
      facets.innerHTML = block('Refdes', f.refdes, 'refdes')
                       + block('Chips',  f.chips,  'chip')
                       + block('Models', f.models, 'model');
      facets.querySelectorAll('.flt-facet').forEach(b => {
        b.addEventListener('click', () => {
          const kind = b.dataset.kind, v = b.dataset.val;
          const input = root.querySelector(`#flt-${kind}`);
          // AND-in: append to comma-list if not already present.
          const existing = input.value.split(',').map(s => s.trim()).filter(Boolean);
          if (!existing.includes(v)) existing.push(v);
          input.value = existing.join(', ');
          offset = 0;
          run();
        });
      });
    }

    function exportCSV() {
      if (!lastData?.results?.length) return;
      const cols = ['id','title','heading','char_count','score','source_url','refdes','chips','models'];
      const csv = [cols.join(',')];
      for (const r of lastData.results) {
        const rd = (r.refdes||[]).map(p=>p.refdes).join('|');
        const cp = (r.chips ||[]).map(p=>p.chip).join('|');
        const md = (r.models||[]).join('|');
        const row = [r.id, r.title, r.heading, r.char_count, r.score, r.source_url, rd, cp, md];
        csv.push(row.map(v => {
          const s = String(v ?? '').replace(/"/g, '""');
          return /[,\n"]/.test(s) ? `"${s}"` : s;
        }).join(','));
      }
      const blob = new Blob([csv.join('\n')], {type: 'text/csv'});
      const url  = URL.createObjectURL(blob);
      const a    = document.createElement('a');
      a.href = url; a.download = `boingtrace-filter-${Date.now()}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    }
  }

  return { init };
})();
