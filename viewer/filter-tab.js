/* viewer/filter-tab.js
 *
 * Unified Search. One text box, with optional inline structured syntax,
 * facet chips that derive from the current result set, and rich cards
 * that surface every extracted field (refdes, chip, model, source).
 *
 *   AmigaFilter.init({
 *     root: document.getElementById('tab-filter'),  // container element
 *     modelCode: 'A4000',                            // optional default model scope
 *     panInCurrentView: (refdes) => {...},
 *     currentBoardDir, viewerKind, chipMap,
 *   });
 *
 * Inline query syntax (the box accepts plain text plus any combination of):
 *   refdes:U175           filter to sections that mention U175
 *   refdes:U175,U176      OR within the field
 *   chip:Paula            scope to one of the named custom chips
 *   model:A4000           scope to one of the Amiga model codes
 *   source:hertell        scope to a single corpus source
 *   source:hertell,eab    OR-list of sources
 *   min:500 / max:5000    bound character count
 *   mode:semantic         switch to cosine/embedding ranking
 *   mode:keyword          (default) FTS5 ranking
 *   sort:score|chars|title|recent
 *
 * Anything not matching `key:value` becomes the free-text query that is
 * passed as `q=` (FTS) or as the embedding input (semantic).
 */
window.AmigaFilter = (function () {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]);

  // Recognised structured keys. The values are split on commas at the
  // server boundary (the existing /api/filter supports OR-within-field).
  const KEYS = new Set(['refdes','chip','model','source','min','max','sort','mode']);

  /** Parse `green screen refdes:U175 chip:Paula model:A4000`
   *   into  { refdes:'U175', chip:'Paula', model:'A4000', q:'green screen' }
   *  Keys whose values contain commas keep them ("refdes:U175,U176").
   */
  function parseQuery(text) {
    const out = { q: '' };
    const free = [];
    const tokens = (text || '').match(/"[^"]*"|\S+/g) || [];
    for (const t of tokens) {
      const eq = t.indexOf(':');
      if (eq > 0) {
        const k = t.slice(0, eq).toLowerCase();
        const v = t.slice(eq + 1);
        if (KEYS.has(k)) { out[k] = v; continue; }
      }
      free.push(t);
    }
    out.q = free.join(' ').trim();
    return out;
  }

  /** Build a human-readable description of the active filters. */
  function describe(parsed) {
    const parts = [];
    if (parsed.q)      parts.push(`text matching <code>${esc(parsed.q)}</code>`);
    if (parsed.refdes) parts.push(`refdes <code>${esc(parsed.refdes)}</code>`);
    if (parsed.chip)   parts.push(`chip <code>${esc(parsed.chip)}</code>`);
    if (parsed.model)  parts.push(`model <code>${esc(parsed.model)}</code>`);
    if (parsed.source) parts.push(`source <code>${esc(parsed.source)}</code>`);
    if (parsed.min || parsed.max) {
      parts.push(`chars ${parsed.min || 0}-${parsed.max || '∞'}`);
    }
    if (parsed.mode === 'semantic') parts.push(`<b style="color:#9df">semantic</b> rank`);
    return parts.join(' · ');
  }

  function init(opts) {
    const { root, modelCode, panInCurrentView } = opts;
    root.innerHTML = `
      <div class="srch-wrap">
        <input id="srch-input" autocomplete="off" spellcheck="false"
               placeholder='e.g. "yellow screen" or refdes:U175 model:A4000'>
        <button type="button" id="srch-go">Search</button>
      </div>
      <div class="srch-hint">
        Plain text + optional <code>refdes:</code>, <code>chip:</code>,
        <code>model:</code>, <code>min:</code>, <code>max:</code>,
        <code>mode:semantic</code>, <code>sort:</code>.
        Comma-list inside a field = OR (<code>refdes:U175,U176</code>).
      </div>
      <div id="srch-mode">
        <label><input type="radio" name="srch-mode-radio" value="keyword" checked> keyword (FTS5)</label>
        <label><input type="radio" name="srch-mode-radio" value="semantic"> semantic (cosine over embeddings)</label>
      </div>
      <div id="srch-desc" class="srch-desc"></div>
      <div id="srch-facets" class="srch-facets"></div>
      <div id="srch-results" class="srch-results placeholder">no query yet.</div>
    `;

    const input    = root.querySelector('#srch-input');
    const go       = root.querySelector('#srch-go');
    const desc     = root.querySelector('#srch-desc');
    const facets   = root.querySelector('#srch-facets');
    const results  = root.querySelector('#srch-results');

    let lastData = null;
    let offset = 0;
    const LIMIT = 25;

    // Seed with the current board's model scope so the first query is
    // already scoped to what the user is looking at.
    if (modelCode) input.value = `model:${modelCode} `;

    go.addEventListener('click', () => { offset = 0; run(); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); offset = 0; run(); }
    });
    root.querySelectorAll('input[name=srch-mode-radio]').forEach(r =>
      r.addEventListener('change', () => { offset = 0; run(); }));

    async function run() {
      const parsed = parseQuery(input.value);
      const mode = (root.querySelector('input[name=srch-mode-radio]:checked') || {}).value || 'keyword';
      desc.innerHTML = describe(parsed) || '<span style="color:#666;">set any filter or type free text to begin</span>';

      // Both modes hit /api/filter. Keyword mode passes `q=` as FTS5 syntax
      // and gets the existing score; semantic mode hits /api/semantic and
      // we then enrich each hit with the structured filters via /api/filter
      // intersection if needed.
      // For simplicity, when mode=semantic we just call /api/semantic
      // (which handles model scoping); inline structured filters apart
      // from `model:` are ignored in semantic mode (and surfaced as a
      // hint).
      results.className = 'srch-results placeholder';
      results.textContent = mode === 'semantic'
        ? 'embedding + cosine ranking…'
        : 'searching…';
      try {
        if (mode === 'semantic') {
          const u = new URL('/api/semantic', location.origin);
          u.searchParams.set('q', parsed.q || input.value);
          if (parsed.model) u.searchParams.set('model', parsed.model);
          u.searchParams.set('limit', String(LIMIT));
          const r = await fetch(u);
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          const d = await r.json();
          lastData = { ...d, total: d.count, offset: 0, semantic: true, parsed };
        } else {
          const u = new URL('/api/filter', location.origin);
          if (parsed.q)      u.searchParams.set('q',         parsed.q);
          if (parsed.refdes) u.searchParams.set('refdes',    parsed.refdes);
          if (parsed.chip)   u.searchParams.set('chip',      parsed.chip);
          if (parsed.model)  u.searchParams.set('model',     parsed.model);
          if (parsed.source) u.searchParams.set('source',    parsed.source);
          if (parsed.min)    u.searchParams.set('min_chars', parsed.min);
          if (parsed.max)    u.searchParams.set('max_chars', parsed.max);
          if (parsed.sort)   u.searchParams.set('sort',      parsed.sort);
          u.searchParams.set('limit',  String(LIMIT));
          u.searchParams.set('offset', String(offset));
          const r = await fetch(u);
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          lastData = { ...await r.json(), semantic: false, parsed };
        }
      } catch (e) {
        results.className = 'srch-results placeholder';
        results.textContent = `search error: ${e.message}`;
        return;
      }
      renderResults();
      renderFacets();
    }

    function rankBadge(score, semantic) {
      if (semantic) return `<span class="srch-rank semantic" title="cosine similarity 0..1">sim ${(score).toFixed(3)}</span>`;
      return `<span class="srch-rank" title="filter score (refdes/chip count, etc.)">score ${score}</span>`;
    }

    function renderResults() {
      const d = lastData; if (!d) return;
      const rows = d.results || [];
      if (!rows.length) {
        results.className = 'srch-results placeholder';
        results.textContent = 'no matches.';
        return;
      }
      results.className = 'srch-results';
      const cards = rows.map(r => {
        const refdesPills = (r.refdes || []).slice(0, 8).map(p =>
          window.AmigaJumpMenu
            ? AmigaJumpMenu.pillHTML({ kind: 'refdes', value: p.refdes, count: p.cnt })
            : `<span>${esc(p.refdes)} ${p.cnt}×</span>`
        ).join('');
        const chipPills = (r.chips || []).slice(0, 4).map(p =>
          window.AmigaJumpMenu
            ? AmigaJumpMenu.pillHTML({ kind: 'chip', value: p.chip, count: p.cnt })
            : `<span>${esc(p.chip)} ${p.cnt}×</span>`
        ).join('');
        const modelChips = (r.models || []).map(m =>
          `<span class="srch-modelchip">${esc(m)}</span>`).join('');
        const sourceHost = (() => {
          try { return new URL(r.source_url).host; } catch (e) { return ''; }
        })();
        // Server-derived friendly label (hertell/youtube/eab/amigawiki/other).
        // Falls back to host parse for semantic-mode hits, where the row
        // comes from /api/semantic which doesn't tag a source.
        const srcLabel = r.source || (
          /youtube/.test(sourceHost) ? 'youtube'
          : /hertell/.test(sourceHost) ? 'hertell'
          : /eab\.abime/.test(sourceHost) ? 'eab'
          : /amigawiki/.test(sourceHost) ? 'amigawiki'
          : 'other'
        );
        const score = d.semantic ? r.similarity : (r.score ?? 0);
        const snippet = r.snippet ? `<div class="srch-snippet">${r.snippet}</div>` : '';
        return `<div class="srch-card">
          <div class="srch-card-head">
            <a class="srch-title" href="${esc(r.source_url)}" target="_blank">
              ${esc(r.title || '(untitled)')}
            </a>
            <span class="srch-source srch-source-${esc(srcLabel)}"
                  title="click to filter to source:${esc(srcLabel)}"
                  data-source="${esc(srcLabel)}">${esc(srcLabel)}</span>
            <span class="srch-host">${esc(sourceHost)}</span>
          </div>
          <div class="srch-card-meta">
            <span class="srch-heading">§ ${esc(r.heading || '(intro)')}</span>
            <span class="srch-len">${r.char_count} chars</span>
            ${rankBadge(score, d.semantic)}
            ${modelChips}
          </div>
          ${snippet}
          ${refdesPills || chipPills
            ? `<div class="srch-pills">${refdesPills}${chipPills}</div>`
            : ''}
          <div class="srch-card-foot">
            <a href="/api/section/${r.id}" target="_blank">section JSON</a>
          </div>
        </div>`;
      }).join('');

      // Paging — only relevant for keyword mode.
      let pager = '';
      if (!d.semantic) {
        const total = d.total ?? rows.length;
        const showing = `${offset+1}-${offset+rows.length}`;
        const prevDisabled = offset === 0 ? 'disabled' : '';
        const nextDisabled = (offset + rows.length >= total) ? 'disabled' : '';
        pager = `<div class="srch-page">
          <button id="srch-prev" ${prevDisabled}>← prev</button>
          <span>${showing} of ${total}</span>
          <button id="srch-next" ${nextDisabled}>next →</button>
          <button id="srch-csv" title="Export this page as CSV">CSV</button>
        </div>`;
      } else {
        pager = `<div class="srch-page semantic">top ${rows.length} by similarity</div>`;
      }
      results.innerHTML = cards + pager;

      const prev = results.querySelector('#srch-prev');
      const next = results.querySelector('#srch-next');
      const csv  = results.querySelector('#srch-csv');
      if (prev) prev.addEventListener('click', () => { offset = Math.max(0, offset - LIMIT); run(); });
      if (next) next.addEventListener('click', () => { offset += LIMIT; run(); });
      if (csv)  csv.addEventListener('click', exportCSV);

      // Click a per-card source pill to add `source:LABEL` to the query —
      // same behaviour as the source facet row above the results.
      results.querySelectorAll('.srch-source[data-source]').forEach(p => {
        p.addEventListener('click', (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          addOrExtendFilter('source', p.dataset.source);
          offset = 0;
          run();
        });
      });

      if (window.AmigaJumpMenu) {
        AmigaJumpMenu.bindIn(results, {
          currentBoardDir: opts.currentBoardDir,
          modelCode:       opts.modelCode,
          viewerKind:      opts.viewerKind || 'kicanvas',
          chipMap:         opts.chipMap || {},
          panInCurrentView,
        });
      }
    }

    function renderFacets() {
      const d = lastData; if (!d) return;
      // /api/semantic doesn't return facets; only show them in keyword mode.
      if (d.semantic) {
        facets.innerHTML = '<span style="color:#666;font-size:11px;">facets are only available in keyword mode.</span>';
        return;
      }
      const f = d.facets || {};
      const block = (label, items, key) => {
        if (!items?.length) return '';
        const pills = items.slice(0, 12).map(it => {
          const v = it.refdes || it.chip || it.model || it.source;
          // For sources, paint the chip in the same colour as the per-card
          // source pill so the user reads "this chip filters to that pill".
          const extra = key === 'source' ? ` srch-source-${esc(v)}` : '';
          return `<button class="srch-facet${extra}" data-key="${key}" data-val="${esc(v)}">
                    ${esc(v)} <small>${it.n}</small>
                  </button>`;
        }).join('');
        return `<div class="srch-facet-row"><b>${label}</b>${pills}</div>`;
      };
      facets.innerHTML = block('refdes',  f.refdes,  'refdes')
                       + block('chips',   f.chips,   'chip')
                       + block('models',  f.models,  'model')
                       + block('sources', f.sources, 'source');
      facets.querySelectorAll('.srch-facet').forEach(b => {
        b.addEventListener('click', () => {
          addOrExtendFilter(b.dataset.key, b.dataset.val);
          offset = 0;
          run();
        });
      });
    }

    /** Append `key:val` to the search box, or extend the existing
     *  `key:a,b,…` token in-place with `val`. Used by both the facet row
     *  and the per-card source pill so they behave identically.
     */
    function addOrExtendFilter(key, val) {
      const txt = input.value;
      const rx = new RegExp(`(^|\\s)${key}:([^\\s]+)`);
      let next;
      if (rx.test(txt)) {
        next = txt.replace(rx, (m, lead, vals) => {
          const set = new Set(vals.split(','));
          set.add(val);
          return `${lead}${key}:${[...set].join(',')}`;
        });
      } else {
        next = (txt.trim() + ` ${key}:${val}`).trim();
      }
      input.value = next + ' ';
    }

    function exportCSV() {
      if (!lastData?.results?.length) return;
      const cols = ['id','title','heading','char_count','score','source_url','refdes','chips','models'];
      const csv = [cols.join(',')];
      for (const r of lastData.results) {
        const rd = (r.refdes||[]).map(p=>p.refdes).join('|');
        const cp = (r.chips ||[]).map(p=>p.chip).join('|');
        const md = (r.models||[]).join('|');
        const score = lastData.semantic ? r.similarity : r.score;
        const row = [r.id, r.title, r.heading, r.char_count, score, r.source_url, rd, cp, md];
        csv.push(row.map(v => {
          const s = String(v ?? '').replace(/"/g, '""');
          return /[,\n"]/.test(s) ? `"${s}"` : s;
        }).join(','));
      }
      const blob = new Blob([csv.join('\n')], { type: 'text/csv' });
      const url  = URL.createObjectURL(blob);
      const a    = document.createElement('a');
      a.href = url; a.download = `boingtrace-search-${Date.now()}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    }

    // If we were initialised with a model scope, run an empty initial query
    // so the user sees a populated facet list / sample results right away.
    if (modelCode) {
      // Defer so the panel mounts first.
      setTimeout(() => run(), 30);
    }
  }

  return { init, parseQuery };
})();
