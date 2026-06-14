/* viewer/jump-menu.js
 *
 * Shared "destination chooser" for refdes / chip pills.
 *
 * Renders pills of the form:
 *     [ U200  3× ▾ ]
 *
 * Clicking the body fires the host page's `panInCurrentView` callback
 * (the most common action — pan/highlight whatever viewer is open).
 *
 * Clicking the ▾ caret opens a popover listing every possible destination:
 *     📍 Pan this view            (the current page)
 *     🎯 Interactive PCB          (board.html with KiCanvas) — when available
 *     🖼 SVG PCB                  (board-svg.html)            — when available
 *     📐 KiCad schematic sheet    (sch.html, async lookup)    — when indexed
 *     📄 AmigaWiki PDF            (raw PDF + #page=N)         — when indexed
 *
 * Unavailable destinations are greyed out with a one-line reason.
 *
 * Usage in a host page:
 *   const html = AmigaJumpMenu.pillHTML({kind:'refdes', value:'U200', count:3});
 *   container.innerHTML = html + ...;
 *   AmigaJumpMenu.bindIn(container, {
 *     currentBoardDir: 'amiga2000-rev6.2',
 *     modelCode:       'A2000',
 *     viewerKind:      'kicanvas',     // 'kicanvas' | 'svg' | 'sch'
 *     chipMap:         {Paula: {refdes:'U200', svg_path:'...'}},
 *     panInCurrentView: (refdes) => { ... }
 *   });
 */
window.AmigaJumpMenu = (function () {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]);

  // ---- boards manifest cache -------------------------------------------
  let boardsManifest = null;
  let boardsPromise  = null;
  function loadBoards() {
    if (boardsManifest) return Promise.resolve(boardsManifest);
    if (boardsPromise) return boardsPromise;
    boardsPromise = fetch('/api/boards')
      .then(r => r.json())
      .then(d => { boardsManifest = d.boards || []; return boardsManifest; })
      .catch(_ => { boardsManifest = []; return boardsManifest; });
    return boardsPromise;
  }

  // Find the best board for a model, preferring `kind` if specified.
  function boardForModel(model, kind) {
    if (!boardsManifest) return null;
    const m = (model || '').toUpperCase();
    const matches = boardsManifest.filter(b => (b.model || '').toUpperCase() === m);
    if (!matches.length) return null;
    if (kind === 'kicanvas') return matches.find(b => b.kicanvas)  || null;
    if (kind === 'svg')      return matches.find(b => b.svg)       || null;
    if (kind === 'netscope') return matches.find(b => b.netscope)  || null;
    return matches[0];
  }

  // ---- pill HTML --------------------------------------------------------
  /**
   * Render a destination chip.
   *  kind: 'refdes' | 'chip'
   *  value: the refdes (e.g. 'U200') or chip name (e.g. 'Paula')
   *  count: optional badge count (e.g. mentions in section)
   *  label: optional display override (defaults to value)
   *  validated: optional bool — false adds .unvalidated style (for known-bad refdes)
   */
  function pillHTML({ kind, value, count, label, validated, title }) {
    const cls = `dchip dchip-${kind}${validated === false ? ' unvalidated' : ''}`;
    const c = (count != null && count !== '') ? `<span class="dchip-cnt">${esc(count)}×</span>` : '';
    const tag = esc(label || value);
    const goTip = title || (kind === 'chip'
      ? `Find ${value} in the current view (click ▾ for more places)`
      : `Pan to ${value} in the current view (click ▾ for more places)`);
    return `<span class="${cls}" data-kind="${esc(kind)}" data-value="${esc(value)}"
      ><button class="dchip-go" type="button" title="${esc(goTip)}">${tag}${c}</button
      ><button class="dchip-menu" type="button" title="open ${esc(value)} in…"
               aria-haspopup="true" aria-expanded="false">▾</button></span>`;
  }

  // ---- popover ----------------------------------------------------------
  let currentPop = null;
  function closeMenu() {
    if (currentPop) { currentPop.remove(); currentPop = null; }
  }

  function positionPopover(pop, anchor) {
    const r = anchor.getBoundingClientRect();
    pop.style.position = 'fixed';
    const vw = window.innerWidth, vh = window.innerHeight;
    // Render hidden first to measure.
    pop.style.visibility = 'hidden';
    document.body.appendChild(pop);
    const pw = pop.offsetWidth || 280;
    const ph = pop.offsetHeight || 200;
    let left = r.right - pw;
    if (left < 8) left = 8;
    if (left + pw > vw - 8) left = vw - pw - 8;
    let top = r.bottom + 6;
    if (top + ph > vh - 8) top = Math.max(8, r.top - ph - 6);
    pop.style.left = left + 'px';
    pop.style.top  = top + 'px';
    pop.style.zIndex = '9999';
    pop.style.visibility = '';
  }

  function setOption(pop, act, { enabled, sub }) {
    const b = pop.querySelector(`button.dchip-opt[data-act="${act}"]`);
    if (!b) return;
    b.disabled = !enabled;
    b.classList.toggle('disabled', !enabled);
    const s = b.querySelector('.dchip-sub');
    if (s) s.textContent = sub || '';
  }

  function buildMenu(value, kind, ctx, chipInfo) {
    const pop = document.createElement('div');
    pop.className = 'dchip-pop';
    pop.setAttribute('role', 'menu');
    const heading = kind === 'chip'
      ? `Open chip <code>${esc(value)}</code> in…`
      : `Open <code>${esc(value)}</code> in…`;
    pop.innerHTML = `
      <div class="dchip-pop-title">${heading}</div>
      <div class="dchip-bom" style="display:none;"></div>
      <button class="dchip-opt dchip-opt-pan" type="button" data-act="pan">
        <span class="dchip-opt-ic">📍</span>
        <span class="dchip-opt-lbl"><b>Pan / highlight in this view</b><br><small class="dchip-sub"></small></span>
      </button>
      <button class="dchip-opt dchip-opt-kicanvas" type="button" data-act="kicanvas">
        <span class="dchip-opt-ic">🎯</span>
        <span class="dchip-opt-lbl"><b>Interactive PCB (KiCanvas)</b><br><small class="dchip-sub">checking…</small></span>
      </button>
      <button class="dchip-opt dchip-opt-svg" type="button" data-act="svg-pcb">
        <span class="dchip-opt-ic">🖼</span>
        <span class="dchip-opt-lbl"><b>SVG PCB view</b><br><small class="dchip-sub">checking…</small></span>
      </button>
      <button class="dchip-opt dchip-opt-netscope" type="button" data-act="netscope">
        <span class="dchip-opt-ic">🧭</span>
        <span class="dchip-opt-lbl"><b>NetScope PCB explorer</b><br><small class="dchip-sub">checking…</small></span>
      </button>
      <button class="dchip-opt dchip-opt-sch" type="button" data-act="sch">
        <span class="dchip-opt-ic">📐</span>
        <span class="dchip-opt-lbl"><b>KiCad schematic sheet (SVG)</b><br><small class="dchip-sub">checking…</small></span>
      </button>
      <button class="dchip-opt dchip-opt-pdf" type="button" data-act="pdf">
        <span class="dchip-opt-ic">📄</span>
        <span class="dchip-opt-lbl"><b>AmigaWiki PDF schematic</b><br><small class="dchip-sub">checking…</small></span>
      </button>
    `;
    return pop;
  }

  // Resolve a refdes to KiCad sheet + PDF page via the API.
  function resolveDest(refdes, ctx) {
    const url = new URL('/api/schematic-pages', location.origin);
    url.searchParams.set('refdes', refdes);
    if (ctx.modelCode)       url.searchParams.set('model', ctx.modelCode);
    if (ctx.currentBoardDir) url.searchParams.set('board', ctx.currentBoardDir);
    return fetch(url).then(r => r.json())
      .then(d => ({ kicad: (d.kicad_matches || [])[0], pdf: (d.pdf_matches || [])[0] }))
      .catch(_ => ({ kicad: null, pdf: null }));
  }

  function openMenu(anchor, value, kind, ctx) {
    closeMenu();
    const chipInfo = (kind === 'chip' && ctx.chipMap) ? (ctx.chipMap[value] || null) : null;
    // For chip pills, the schematic sheet is known synchronously from chipMap.
    // The refdes we use for PCB-side actions is chipInfo.refdes if available.
    const refdesForJump = (kind === 'chip')
      ? (chipInfo && chipInfo.refdes) || null
      : value;

    const pop = buildMenu(value, kind, ctx, chipInfo);
    positionPopover(pop, anchor);
    currentPop = pop;
    anchor.querySelector('.dchip-menu').setAttribute('aria-expanded', 'true');

    // Resolve target boards from manifest.
    const kicanvasBoard = boardForModel(ctx.modelCode, 'kicanvas');
    const svgBoard      = boardForModel(ctx.modelCode, 'svg');
    const netscopeBoard = boardForModel(ctx.modelCode, 'netscope');

    // 📍 Pan in this view
    const viewerLabel = ctx.viewerKind === 'kicanvas' ? 'this interactive PCB'
                      : ctx.viewerKind === 'svg'      ? 'this SVG PCB'
                      : ctx.viewerKind === 'sch'      ? 'this schematic sheet'
                      : 'this view';
    const canPan = !!ctx.panInCurrentView && (kind === 'refdes' || !!refdesForJump);
    setOption(pop, 'pan', {
      enabled: canPan,
      sub: canPan
        ? (kind === 'chip' && refdesForJump
            ? `find ${refdesForJump} on ${viewerLabel}`
            : `centre & highlight on ${viewerLabel}`)
        : (kind === 'chip' ? `no refdes known for ${value} on this board` : 'not available'),
    });

    // 🎯 Interactive PCB
    if (kicanvasBoard) {
      const onIt = ctx.currentBoardDir === kicanvasBoard.dir && ctx.viewerKind === 'kicanvas';
      setOption(pop, 'kicanvas', {
        enabled: true,
        sub: `${kicanvasBoard.label}${onIt ? ' (already open — opens a new tab)' : ''}`,
      });
    } else {
      setOption(pop, 'kicanvas', {
        enabled: false,
        sub: ctx.modelCode
          ? `no interactive KiCanvas board for ${ctx.modelCode}`
          : 'unknown board — model not detected',
      });
    }

    // 🖼 SVG PCB
    if (svgBoard) {
      const onIt = ctx.currentBoardDir === svgBoard.dir && ctx.viewerKind === 'svg';
      setOption(pop, 'svg-pcb', {
        enabled: true,
        sub: `${svgBoard.label}${onIt ? ' (already open — opens a new tab)' : ''}`,
      });
    } else {
      setOption(pop, 'svg-pcb', {
        enabled: false,
        sub: ctx.modelCode
          ? `no SVG-rendered PCB for ${ctx.modelCode}`
          : 'unknown board — model not detected',
      });
    }

    // 🧭 NetScope PCB explorer
    if (netscopeBoard) {
      const onIt = ctx.currentBoardDir === netscopeBoard.dir && ctx.viewerKind === 'netscope';
      setOption(pop, 'netscope', {
        enabled: true,
        sub: `${netscopeBoard.label}${onIt ? ' (already open — opens a new tab)' : ''}`,
      });
    } else {
      setOption(pop, 'netscope', {
        enabled: false,
        sub: ctx.modelCode
          ? `no NetScope mirror for ${ctx.modelCode}`
          : 'unknown board — model not detected',
      });
    }

    // BOM: if we're on a board AND have a refdes to look up, fetch its
    // {value, footprint, sheet, source} from /api/bom and render in the
    // little header chip above the action list. Failure modes are quiet —
    // older boards may have no BOM, and that's fine.
    if (ctx.currentBoardDir && refdesForJump) {
      fetch(`/api/bom/${encodeURIComponent(ctx.currentBoardDir)}/${encodeURIComponent(refdesForJump)}`)
        .then(r => r.ok ? r.json() : null)
        .then(d => {
          if (!d || !pop.isConnected) return;
          const box = pop.querySelector('.dchip-bom');
          if (!box) return;
          const parts = [];
          if (d.value)     parts.push(`<span><b>value</b> <code>${esc(d.value)}</code></span>`);
          if (d.footprint) parts.push(`<span><b>fp</b> <code>${esc(d.footprint)}</code></span>`);
          if (d.sheet)     parts.push(`<span><b>sheet</b> <code>${esc(d.sheet)}</code></span>`);
          if (!parts.length) return;
          box.innerHTML = parts.join(' &nbsp;·&nbsp; ');
          box.style.display = 'block';
        })
        .catch(_ => {});
    }

    // Community notes: cross-board annotations for this refdes, surfaced
    // inside the popover. Quiet on miss (most refdes won't have notes).
    if (refdesForJump) {
      fetch(`/api/refdes/${encodeURIComponent(refdesForJump)}/notes?limit=3`)
        .then(r => r.ok ? r.json() : null)
        .then(d => {
          if (!d || !d.notes || !d.notes.length || !pop.isConnected) return;
          const titleEl = pop.querySelector('.dchip-pop-title');
          if (!titleEl) return;
          const html = d.notes.map(n => {
            const author = n.author_name ? esc(n.author_name) : 'anon';
            const snippet = esc((n.body || '').slice(0, 120));
            return `<div class="dchip-note"><b>${author}</b> on ${esc(n.board)}: ${snippet}</div>`;
          }).join('');
          const section = document.createElement('div');
          section.className = 'dchip-notes';
          section.innerHTML = `<div class="dchip-notes-label">Community notes (${d.count})</div>${html}`;
          titleEl.insertAdjacentElement('afterend', section);
        })
        .catch(_ => {});
    }

    // Async-resolve sch + pdf (use the chip's known sheet if we have one).
    pop.__resolved = { kicanvasBoard, svgBoard, netscopeBoard,
                       kicad: null, pdf: null,
                       refdesForJump, chipInfo };
    if (chipInfo && chipInfo.svg_path) {
      pop.__resolved.kicad = {
        svg_path:   chipInfo.svg_path,
        sheet_name: chipInfo.sheet_name,
        sheet_path: chipInfo.sheet_path,
        refdes:     chipInfo.refdes,
      };
      const sn = chipInfo.sheet_name || '';
      setOption(pop, 'sch', { enabled: true,
        sub: `sheet ${sn}${chipInfo.refdes ? ` (jumps to ${chipInfo.refdes})` : ''}` });
    }

    // We can resolve PDF / further KiCad matches by refdes only.
    const refdesToResolve = refdesForJump;
    if (refdesToResolve) {
      resolveDest(refdesToResolve, ctx).then(({kicad, pdf}) => {
        // Don't clobber a chip's known sheet with a less-specific match.
        if (kicad && !pop.__resolved.kicad) {
          pop.__resolved.kicad = kicad;
          setOption(pop, 'sch', { enabled: true,
            sub: `sheet ${kicad.sheet_name || ''}` });
        } else if (!pop.__resolved.kicad) {
          setOption(pop, 'sch', { enabled: false, sub: 'no KiCad sheet indexed for this refdes' });
        }
        if (pdf) {
          pop.__resolved.pdf = pdf;
          // xy hit → interactive pdf-jump viewer with highlight; else page anchor.
          setOption(pop, 'pdf', { enabled: true,
            sub: pdf.xy
              ? `${pdf.pdf} · p. ${pdf.page} · interactive pan+highlight`
              : `${pdf.pdf} · p. ${pdf.page}` });
        } else {
          setOption(pop, 'pdf', { enabled: false, sub: 'no PDF page indexed' });
        }
      });
    } else {
      if (!pop.__resolved.kicad) setOption(pop, 'sch', { enabled: false, sub: `no schematic info for chip ${value}` });
      setOption(pop, 'pdf', { enabled: false, sub: `chip ${value} — no PDF lookup` });
    }

    pop.addEventListener('click', (e) => {
      const b = e.target.closest('.dchip-opt');
      if (!b || b.disabled) return;
      dispatchAction(b.dataset.act, value, kind, ctx, pop.__resolved);
      closeMenu();
      anchor.querySelector('.dchip-menu').setAttribute('aria-expanded', 'false');
    });
  }

  function dispatchAction(act, value, kind, ctx, res) {
    const refdesForJump = res.refdesForJump || (kind === 'refdes' ? value : null);
    if (act === 'pan' && ctx.panInCurrentView) {
      ctx.panInCurrentView(refdesForJump || value);
      return;
    }
    if (act === 'kicanvas' && res.kicanvasBoard) {
      const b = res.kicanvasBoard;
      let url = `./board.html?board=${encodeURIComponent(b.dir)}&pcb=${encodeURIComponent(b.pcb)}`;
      if (refdesForJump) url += `&refdes=${encodeURIComponent(refdesForJump)}`;
      window.open(url, '_blank');
      return;
    }
    if (act === 'svg-pcb' && res.svgBoard) {
      const b = res.svgBoard;
      let url = `./board-svg.html?board=${encodeURIComponent(b.dir)}&view=top`;
      if (refdesForJump) url += `&refdes=${encodeURIComponent(refdesForJump)}`;
      window.open(url, '_blank');
      return;
    }
    if (act === 'netscope' && res.netscopeBoard) {
      const b = res.netscopeBoard;
      let url = `./board-netscope.html?board=${encodeURIComponent(b.dir)}`;
      if (refdesForJump) url += `&refdes=${encodeURIComponent(refdesForJump)}`;
      window.open(url, '_blank');
      return;
    }
    if (act === 'sch' && res.kicad) {
      let url = `./sch.html?svg=${encodeURIComponent(res.kicad.svg_path)}`;
      const jumpTo = refdesForJump || (res.kicad.refdes || '');
      if (jumpTo) url += `&refdes=${encodeURIComponent(jumpTo)}`;
      if (ctx.currentBoardDir) url += `&board=${encodeURIComponent(ctx.currentBoardDir)}`;
      if (ctx.modelCode)       url += `&model=${encodeURIComponent(ctx.modelCode)}`;
      if (kind === 'chip')     url += `&chip=${encodeURIComponent(value)}`;
      window.open(url, '_blank');
      return;
    }
    if (act === 'pdf' && res.pdf) {
      // Prefer the interactive pdf-jump viewer when we have an xy hit; it
      // pans & highlights the refdes. Fall back to raw PDF + #page when not.
      const useViewer = !!res.pdf.xy && refdesForJump;
      let url;
      if (useViewer) {
        url = `./pdf-jump.html?pdf=${encodeURIComponent(res.pdf.pdf)}`
            + `&refdes=${encodeURIComponent(refdesForJump)}`
            + `&page=${res.pdf.page}`
            + (ctx.currentBoardDir ? `&board=${encodeURIComponent(ctx.currentBoardDir)}` : '')
            + (ctx.modelCode ? `&model=${encodeURIComponent(ctx.modelCode)}` : '');
      } else {
        url = `/pdfs/${encodeURIComponent(res.pdf.pdf)}#page=${res.pdf.page}`;
      }
      window.open(url, '_blank');
      return;
    }
  }

  // ---- click delegation for closing -------------------------------------
  document.addEventListener('click', (e) => {
    if (!currentPop) return;
    if (currentPop.contains(e.target)) return;
    if (e.target.closest('.dchip-menu')) return;
    closeMenu();
    document.querySelectorAll('.dchip-menu[aria-expanded="true"]').forEach(b => b.setAttribute('aria-expanded', 'false'));
  }, true);
  window.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeMenu(); });
  window.addEventListener('resize', closeMenu);
  window.addEventListener('scroll', closeMenu, true);

  // ---- public bind helper -----------------------------------------------
  /**
   * Attach handlers to every .dchip inside `root`.
   * Pulls the boards manifest into memory once (cached).
   */
  function bindIn(root, ctx) {
    loadBoards();
    root.querySelectorAll('.dchip').forEach(chip => {
      if (chip.__amigaBound) return; chip.__amigaBound = true;
      const value = chip.dataset.value;
      const kind  = chip.dataset.kind;
      const go = chip.querySelector('.dchip-go');
      const mn = chip.querySelector('.dchip-menu');
      if (go) go.addEventListener('click', (e) => {
        e.preventDefault();
        const chipInfo = (kind === 'chip' && ctx.chipMap) ? (ctx.chipMap[value] || null) : null;
        const refdesForJump = kind === 'refdes' ? value : (chipInfo && chipInfo.refdes) || null;
        if (refdesForJump && ctx.panInCurrentView) ctx.panInCurrentView(refdesForJump);
        else if (kind === 'chip' && ctx.onChipDefault) ctx.onChipDefault(value);
        // For chips with no refdes mapping, do nothing — caret menu will show why.
      });
      if (mn) mn.addEventListener('click', async (e) => {
        e.preventDefault(); e.stopPropagation();
        await loadBoards();
        openMenu(chip, value, kind, ctx);
      });
    });
  }

  return { pillHTML, bindIn, loadBoards, closeMenu };
})();
