/* viewer/ask-tab.js
 *
 * Shared "Ask" tab UI. Wires:
 *   - model picker (llama3.2 / nemotron / custom)
 *   - per-check action buttons (PCB jump, schematic PDF page, open board)
 *   - sources list
 *
 * Callers wire concrete behavior via callbacks:
 *   onJump(refdes)            — pan/zoom the current viewer to a refdes
 *   onPdfPage(pdf, page)      — open a PDF at a specific page
 *   onSwitchBoard(boardDir)   — navigate to a different board's viewer page
 *   onAskRefdes(refdes)       — secondary action; pin to lookup tab
 */
window.AmigaAsk = (function () {
  'use strict';

  const esc = (s) => String(s ?? '').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'})[c]);
  const LS_KEY = 'amiga.chatModel';

  // Models we know are present in this user's Ollama install (built from
  // `ollama list`). Custom URLs/models can be typed in the override box.
  const KNOWN_MODELS = [
    { id: '', label: 'default (llama3.2)' },
    { id: 'llama3.2:latest', label: 'llama3.2 · fast' },
    { id: 'nemotron:latest', label: 'nemotron 70B · highest quality (slow)' },
    { id: 'mistral-small:latest', label: 'mistral-small 24B' },
    { id: 'llama3.3:latest', label: 'llama3.3 70B' },
    { id: 'qwen2.5-coder:7b', label: 'qwen2.5-coder 7B' },
    { id: 'deepseek-r1:latest', label: 'deepseek-r1 7B (reasoning)' },
  ];

  let boardsManifest = null;
  async function loadBoardsManifest() {
    if (boardsManifest) return boardsManifest;
    try {
      const r = await fetch('/api/boards');
      boardsManifest = (await r.json()).boards || [];
    } catch (e) {
      boardsManifest = [];
    }
    return boardsManifest;
  }

  function boardDirForModel(model) {
    if (!model || !boardsManifest) return null;
    const m = model.toUpperCase();
    const match = boardsManifest.find(b => (b.model || '').toUpperCase() === m);
    return match ? match : null;
  }

  function init(opts) {
    const { root, input, submit, model, currentBoardDir, viewerKind, chipMap,
            onJump, onPdfPage, onSwitchBoard, onAskRefdes } = opts;
    let chatModel = localStorage.getItem(LS_KEY) || '';
    let lastResponse = null;

    // ---- header controls: model picker ------------------------------------
    const controls = document.createElement('div');
    controls.className = 'ask-controls';
    controls.innerHTML = `
      <label>Model:
        <select id="ask-chat-model"></select>
      </label>
      <span class="ask-model-status" id="ask-model-status" title="server-side default + reachability"></span>
    `;
    root.appendChild(controls);
    const sel = controls.querySelector('#ask-chat-model');
    const statusEl = controls.querySelector('#ask-model-status');

    // Ask the server which models are actually pulled. Disable the rest
    // and re-label them as "(not pulled)" so picking one never yields a
    // bare 404 the user has to interpret.
    let availableModels = new Set();   // populated below; until then, allow all
    let serverDefault = '';
    fetch('/api/llm/health').then(r => r.json()).then(h => {
      availableModels = new Set((h.models || []).map(m => m.toLowerCase()));
      serverDefault = (h.chat_model || '').toLowerCase();
      // Refresh every option's enabled/disabled state.
      for (const o of sel.options) {
        const id = (o.value || serverDefault).toLowerCase();
        const present = !id || availableModels.has(id);
        o.disabled = !present;
        if (!present) {
          if (!o.textContent.endsWith(' (not pulled)'))
            o.textContent = o.textContent + ' (not pulled)';
        }
      }
      const reachable = h.reachable ? '✓' : '✗';
      const url = (h.ollama_url || '').replace(/^https?:\/\//, '');
      statusEl.textContent = `${reachable} ${url} · default ${h.chat_model || '?'}`;
      statusEl.style.color = h.reachable ? '#6f9' : '#fa8';
    }).catch(_ => {
      statusEl.textContent = '? llm/health unreachable';
      statusEl.style.color = '#fa8';
    });

    for (const m of KNOWN_MODELS) {
      const o = document.createElement('option');
      o.value = m.id; o.textContent = m.label;
      if (m.id === chatModel) o.selected = true;
      sel.appendChild(o);
    }
    sel.addEventListener('change', () => {
      chatModel = sel.value;
      localStorage.setItem(LS_KEY, chatModel);
    });

    // ---- output area ------------------------------------------------------
    const out = document.createElement('div');
    out.id = 'ask-output';
    out.className = 'placeholder';
    out.textContent = 'ask a symptom — e.g. "yellow screen on boot" or "no audio on my A1200"';
    root.appendChild(out);

    submit.addEventListener('click', (e) => {
      e.preventDefault();
      runQuery(input.value);
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); runQuery(input.value); }
    });

    loadBoardsManifest();

    async function runQuery(q) {
      q = (q || '').trim();
      if (q.length < 3) return;
      out.classList.remove('placeholder');
      const modelLabel = chatModel ? esc(chatModel) : 'default';
      out.innerHTML = `<div class="thinking">thinking via ${modelLabel}…</div>`;

      const url = new URL('/api/advise', location.origin);
      url.searchParams.set('q', q);
      if (model) url.searchParams.set('model', model);
      if (chatModel) url.searchParams.set('chat_model', chatModel);

      try {
        const r = await fetch(url);
        if (!r.ok) {
          // Surface the server's `detail` so a 503 like "AI service
          // unavailable: spark.local unreachable" is visible instead of
          // a bare "HTTP 503".
          const j = await r.json().catch(() => ({}));
          throw new Error(j.detail || j.message || `HTTP ${r.status}`);
        }
        const data = await r.json();
        lastResponse = data;
        render(data, q);
      } catch (e) {
        out.innerHTML = `<div class="ask-error">advisor error: ${esc(e.message)}</div>`;
      }
    }

    function buttonsForRefdes(refdes, schPdf) {
      if (!refdes) return '';
      if (window.AmigaJumpMenu) {
        return AmigaJumpMenu.pillHTML({ kind: 'refdes', value: refdes });
      }
      // Fallback if jump-menu.js is missing.
      return `<button class="ask-jump" data-rd="${esc(refdes)}">📍 ${esc(refdes)} on PCB</button>`;
    }

    async function render(data, q) {
      if (data._error) {
        out.innerHTML = `<div class="ask-error">${esc(data._error)}</div>`;
        return;
      }
      await loadBoardsManifest();

      const inferredBoardCard = (() => {
        const target = boardDirForModel(data.model);
        if (!target) return '';
        if (currentBoardDir && target.dir === currentBoardDir) return '';
        const action = target.kicanvas
          ? `<button class="ask-switch" data-dir="${esc(target.dir)}" data-pcb="${esc(target.pcb)}" data-kind="interactive">Open ${esc(target.label)} (interactive)</button>`
          : `<button class="ask-switch" data-dir="${esc(target.dir)}" data-kind="svg">Open ${esc(target.label)} (SVG)</button>`;
        return `<div class="ask-switchcard">${action}</div>`;
      })();

      // Build a map of section_id -> source record so we can render
      // each check's citations as clickable source links.
      const sectionLookup = {};
      for (const s of (data.sources || [])) sectionLookup[s.id] = s;

      const checks = (data.checks || []).map((c, i) => {
        // Normalise refdes; the LLM sometimes returns an array.
        const rds = Array.isArray(c.refdes) ? c.refdes
                  : (c.refdes ? [c.refdes] : []);
        const buttons = rds.map(rd => buttonsForRefdes(rd, c.schematic)).join(' ');
        const chipBadge = c.chip ? `<span class="ask-chip">${esc(c.chip)}</span>` : '';

        // Accept either the new section_ids list or the old single section_id.
        let citedIds = Array.isArray(c.section_ids) ? c.section_ids
                     : (c.section_ids ? [c.section_ids]
                                      : (c.section_id ? [c.section_id] : []));
        citedIds = citedIds.filter(x => Number.isFinite(Number(x)))
                           .map(x => Number(x));

        // Reasoning block. We label it "Why" so the user can scan checks
        // for the rationale, and badge whether it's corpus-cited or
        // circuit-knowledge derived.
        const why = c.why
          ? `<div class="ask-why"><b>Why:</b> ${esc(c.why)}</div>`
          : `<div class="ask-why ask-why-missing">⚠ no reasoning supplied — ask the model to elaborate.</div>`;

        // Citation chips at the bottom of each check, mapping section_ids
        // back to the source link the model read.
        const cites = citedIds.map(sid => {
          const s = sectionLookup[sid];
          if (!s) {
            return `<span class="ask-cite ask-cite-missing"
                          title="section ${sid} wasn't in the retrieved sources">[s${sid}]</span>`;
          }
          return `<a class="ask-cite" href="${esc(s.source_url)}" target="_blank"
                     title="${esc(s.title)} · ${esc(s.heading) || '(intro)'}">
                     [s${sid}] ${esc(s.heading || s.title || '').slice(0, 30)}</a>`;
        }).join(' ');
        const citeBlock = cites
          ? `<div class="ask-cites"><span class="ask-cites-label">Cites:</span> ${cites}</div>`
          : (citedIds.length === 0
              ? `<div class="ask-cites ask-cites-none">From circuit knowledge (no corpus citation).</div>`
              : '');

        const pdfBtn = c.schematic
          ? `<button class="ask-pdf" data-pdf="${esc(c.schematic)}" title="open ${esc(c.schematic)}">📄 ${esc(c.schematic)}</button>`
          : '';
        // Thumbs / "this fixed it" feedback row. Visible whenever we have
        // an llm_log_id to attach votes to — i.e. nearly always. Anonymous
        // users can vote too (keyed by IP server-side).
        const fb = (data.llm_log_id != null)
          ? `<div class="ask-fb" data-log-id="${data.llm_log_id}" data-check-idx="${i}">
               <button class="ask-fb-btn" data-vote="up"    title="helpful">👍</button>
               <button class="ask-fb-btn" data-vote="down"  title="not helpful">👎</button>
               <button class="ask-fb-btn ask-fb-fixed" data-vote="fixed" title="this fixed it">✅ fixed it</button>
             </div>`
          : '';
        return `<li class="ask-check">
                  <div class="ask-step">${i+1}. ${esc(c.step || '')}</div>
                  ${why}
                  ${citeBlock}
                  <div class="ask-meta">${buttons} ${chipBadge} ${pdfBtn}</div>
                  ${fb}
                </li>`;
      }).join('');

      const targets = (data.jump_targets || []).map(t => {
        if (t.kind === 'refdes') {
          return buttonsForRefdes(t.value, null);
        }
        if (t.kind === 'pdf') {
          return `<button class="ask-pdf" data-pdf="${esc(t.value)}">📄 ${esc(t.value)}</button>`;
        }
        return '';
      }).join(' ');

      const sources = (data.sources || []).map(s => `
        <a class="ask-source" id="src-${s.id}" href="${esc(s.source_url)}" target="_blank"
           title="score ${s.score}">
           <span class="ask-source-id">[s${s.id}]</span>
           ${esc(s.title)} · ${esc(s.heading) || '(intro)'}
        </a>
      `).join('');

      const modelPill = data.model
        ? `<span class="ask-modelpill">${esc(data.model)}</span>`
        : '';

      // Split LLM output into a clearly-labelled "AI answer" block and the
      // structured "checks" list. The model badge spells out WHICH model
      // generated this so it doesn't read like canned search results.
      const aiBadge = `<span class="ai-badge" title="response generated by ${esc(data.chat_model_used || '')}">🤖 AI generated</span>`;
      const reasoningBlock = data.reasoning
        ? `<div class="ask-section-label">Reasoning</div>
           <div class="ask-reasoning">${esc(data.reasoning)}</div>`
        : '';
      out.innerHTML = `
        ${inferredBoardCard}
        <div class="ask-section-label">${aiBadge} Most likely cause${data.model ? ` · scoped to ${modelPill}` : ''}</div>
        <div class="ask-summary">${esc(data.summary || '')}</div>
        ${reasoningBlock}
        <div class="ask-section-label">Suggested checks (validated against the schematic ground truth, with reasoning + citations)</div>
        <ol class="ask-checks">${checks || '<li class="placeholder">no specific checks returned</li>'}</ol>
        ${targets ? `<div class="ask-section-label">Quick jumps</div><div class="ask-targets">${targets}</div>` : ''}
        <div class="ask-section-label">Sources the model read (referenced as [sN] in the checks above)</div>
        <div class="ask-sources">${sources}</div>
      `;

      // Wire up legacy buttons.
      out.querySelectorAll('button.ask-jump').forEach(b => {
        b.addEventListener('click', () => onJump && onJump(b.dataset.rd));
      });
      out.querySelectorAll('button.ask-sch').forEach(b => {
        b.addEventListener('click', () => doSchematicJump(b.dataset.rd, b.dataset.pdf || null, data.model));
      });
      out.querySelectorAll('button.ask-pdf').forEach(b => {
        b.addEventListener('click', () => onPdfPage && onPdfPage(b.dataset.pdf, null));
      });
      out.querySelectorAll('button.ask-switch').forEach(b => {
        b.addEventListener('click', () => onSwitchBoard && onSwitchBoard(b.dataset.dir, b.dataset.pcb, b.dataset.kind));
      });

      // Wire up the destination chooser on every refdes/chip pill in the Ask output.
      if (window.AmigaJumpMenu) {
        AmigaJumpMenu.bindIn(out, {
          currentBoardDir,
          modelCode:        model || data.model,
          viewerKind:       viewerKind || 'kicanvas',
          chipMap:          chipMap || {},
          panInCurrentView: onJump,
        });
      }

      // Feedback votes per check. POSTs to /api/advise/feedback; on success
      // the row collapses into a "thanks" line so the user can see we
      // captured it. We allow anonymous votes — auth is optional here.
      out.querySelectorAll('.ask-fb').forEach(row => {
        const logId = Number(row.dataset.logId);
        const checkIdx = Number(row.dataset.checkIdx);
        row.querySelectorAll('button.ask-fb-btn').forEach(b => {
          b.addEventListener('click', async () => {
            const vote = b.dataset.vote;
            try {
              const r = await fetch('/api/advise/feedback', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ llm_log_id: logId, check_idx: checkIdx, vote }),
              });
              if (!r.ok) throw new Error(`HTTP ${r.status}`);
              row.innerHTML = `<small class="ask-fb-thanks">thanks — recorded as <b>${esc(vote)}</b></small>`;
            } catch (e) {
              row.innerHTML += `<small class="ask-fb-err"> failed: ${esc(e.message)}</small>`;
            }
          });
        });
      });
    }

    async function doSchematicJump(refdes, pdfHint, model) {
      const url = new URL('/api/schematic-pages', location.origin);
      url.searchParams.set('refdes', refdes);
      if (model) url.searchParams.set('model', model);
      if (currentBoardDir) url.searchParams.set('board', currentBoardDir);
      try {
        const r = await fetch(url);
        const data = await r.json();
        // Prefer KiCad sheet for the currently-open board.
        const kicad = (data.kicad_matches || [])[0];
        if (kicad && kicad.svg_path) {
          const url = `./sch.html?svg=${encodeURIComponent(kicad.svg_path)}`
                    + `&refdes=${encodeURIComponent(refdes)}`
                    + (currentBoardDir ? `&board=${encodeURIComponent(currentBoardDir)}` : '')
                    + (model ? `&model=${encodeURIComponent(model)}` : '');
          window.open(url, '_blank');
          return;
        }
        // Fall back to the AmigaWiki PDF at the right page.
        const pdfs = data.pdf_matches || [];
        let pick = pdfHint ? pdfs.find(m => m.pdf === pdfHint) : null;
        pick = pick || pdfs[0];
        if (!pick) {
          if (pdfHint && onPdfPage) onPdfPage(pdfHint, null);
          return;
        }
        if (onPdfPage) onPdfPage(pick.pdf, pick.page);
      } catch (e) {
        console.warn('schematic-pages fetch failed', e);
      }
    }
  }

  return { init };
})();
