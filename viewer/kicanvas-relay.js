/*
 * kicanvas-relay.js
 *
 * Bridges KiCanvas's internal `kicanvas:select` events to the outer
 * <kicanvas-embed> host element so callers can do:
 *
 *     embed.addEventListener('kicanvas:select', (e) => { … });
 *
 * Why this exists:
 * KiCanvas dispatches selection events on an internal Viewer instance which
 * extends EventTarget (not Element), so the events don't bubble through the
 * shadow-DOM to the host element. The internal panels (footprints, properties)
 * subscribe via `this.viewer.addEventListener(...)`. We do the same from the
 * outside by walking into kc-board-app / kc-schematic-app once the embed loads.
 *
 * Tested against the kicanvas.org bundle as of 2026-06; if KiCanvas refactors
 * the public surface of kc-board-app this shim is a 30-line fix away.
 */
(function () {
  'use strict';

  /**
   * Attach the relay to one <kicanvas-embed> element. Safe to call multiple
   * times — internal state is stored on the embed itself.
   */
  function attach(embed) {
    if (embed.__amigaRelayAttached) return;
    embed.__amigaRelayAttached = true;

    // KiCanvas builds kc-board-app / kc-schematic-app lazily after the file
    // loads. Wait for kicanvas:load, then retry-walk until we find a viewer.
    embed.addEventListener('kicanvas:load', () => {
      // The load event fires before the inner <kc-*-app> finishes rendering;
      // poll briefly for the viewer to appear.
      const start = Date.now();
      (function tryHook() {
        const inner = findInnerApp(embed);
        const viewer = inner && inner.viewer;
        if (viewer && typeof viewer.addEventListener === 'function') {
          hookViewer(embed, viewer);
          return;
        }
        if (Date.now() - start > 5000) {
          console.warn('[kicanvas-relay] gave up waiting for inner viewer on', embed);
          return;
        }
        requestAnimationFrame(tryHook);
      })();
    }, { once: true });
  }

  function findInnerApp(embed) {
    // The inner app lives in the embed's shadow DOM under <main>.
    const root = embed.shadowRoot || embed;
    return (
      root.querySelector('kc-board-app') ||
      root.querySelector('kc-schematic-app')
    );
  }

  function hookViewer(embed, viewer) {
    // Expose the inner viewer so callers can drive it programmatically
    // (e.g. select a footprint by refdes and zoom to it).
    embed.__amigaViewer = viewer;
    embed.dispatchEvent(new CustomEvent('kicanvas:viewer-ready', {
      detail: { viewer }, bubbles: true, composed: true,
    }));
    viewer.addEventListener('kicanvas:select', (e) => {
      const detail = normalizeDetail(e.detail);
      embed.dispatchEvent(new CustomEvent('kicanvas:select', {
        detail,
        bubbles: true,
        composed: true,
      }));
    });
  }

  /**
   * Programmatically select & zoom to a footprint by its refdes.
   * Returns true if found, false otherwise.
   */
  function jumpToRefdes(embed, refdes) {
    const viewer = embed && embed.__amigaViewer;
    if (!viewer) return false;
    // BoardViewer exposes a board getter via .board.footprints (KiCad sexpr).
    // We hunt for the footprint by reference; KiCanvas's own footprints-panel
    // uses similar walking.
    try {
      const board = viewer.board;
      if (!board || !board.footprints) return false;
      const fp = board.footprints.find(f => (f.reference || '').toUpperCase() === refdes.toUpperCase());
      if (!fp) return false;
      // Use select + zoom_to_selection — both are public methods on the viewer.
      viewer.select(fp);
      if (typeof viewer.zoom_to_selection === 'function') viewer.zoom_to_selection();
      return true;
    } catch (e) {
      console.warn('[kicanvas-relay] jumpToRefdes failed:', e);
      return false;
    }
  }
  window.AmigaKiCanvasRelay.jumpToRefdes = jumpToRefdes;

  /**
   * KiCanvas hands us `{item, previous}` where item is a Footprint or net
   * descriptor. Normalize the most-useful fields into a flat detail object
   * for the consumer; pass the raw item through under `raw` for power use.
   */
  function normalizeDetail(detail) {
    const raw = (detail && detail.item) || null;
    const previous = (detail && detail.previous) || null;
    const out = { kind: null, refdes: null, value: null, footprint: null,
                  netname: null, raw, previous };
    if (!raw) {
      out.kind = 'cleared';
      return out;
    }
    // Footprint: has .reference (the refdes) and .value
    if (typeof raw.reference === 'string') {
      out.kind = 'footprint';
      out.refdes = raw.reference;
      out.value = raw.value || null;
      out.footprint = raw.fpid || raw.lib_id || null;
      return out;
    }
    // Net: has .netname (e.g. "GND", "+5V")
    if (typeof raw.netname === 'string') {
      out.kind = 'net';
      out.netname = raw.netname;
      return out;
    }
    // Fallback: pass kind=unknown so consumers see *something*.
    out.kind = 'unknown';
    return out;
  }

  // Auto-attach to every <kicanvas-embed> already on the page and to any
  // added later (in case the page swaps boards dynamically).
  function autoAttach() {
    document.querySelectorAll('kicanvas-embed').forEach(attach);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', autoAttach);
  } else {
    autoAttach();
  }
  new MutationObserver((muts) => {
    for (const m of muts) {
      for (const node of m.addedNodes) {
        if (node.nodeType === 1) {
          if (node.tagName === 'KICANVAS-EMBED') attach(node);
          node.querySelectorAll && node.querySelectorAll('kicanvas-embed').forEach(attach);
        }
      }
    }
  }).observe(document.documentElement, { childList: true, subtree: true });

  // Expose for manual reattach (e.g. after route change in an SPA).
  window.AmigaKiCanvasRelay = { attach, autoAttach, jumpToRefdes };
})();
