/* viewer/annotations.js
 *
 * Shared user-notes-on-(board, refdes) panel. Used by every board viewer.
 *
 *   AmigaAnnotations.attach(container, {
 *     board: 'a4k',
 *     refdes: 'U400',      // updated whenever selection changes
 *     onCountChange: (n) => {...}
 *   });
 *
 * Renders a small expanding "📝 Notes (N)" block plus an inline form to
 * add a new note. The browser keeps the `client_token` returned by POST
 * /api/annotations in localStorage so the same browser can edit/delete
 * its own notes later — others see them but can't modify.
 */
window.AmigaAnnotations = (function () {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]);

  // localStorage map: { [annotation_id]: client_token }
  const OWN_KEY = 'amiga.annotations.owned';
  function loadOwn() {
    try { return JSON.parse(localStorage.getItem(OWN_KEY) || '{}'); }
    catch (e) { return {}; }
  }
  function rememberOwn(id, token) {
    const m = loadOwn();
    m[id] = token;
    localStorage.setItem(OWN_KEY, JSON.stringify(m));
  }
  function forgetOwn(id) {
    const m = loadOwn();
    delete m[id];
    localStorage.setItem(OWN_KEY, JSON.stringify(m));
  }

  function tsLabel(epoch) {
    if (!epoch) return '';
    const d = new Date(epoch * 1000);
    return d.toLocaleString();
  }

  // Per-board cache of refdes→count, refreshed lazily.
  const countsByBoard = new Map();
  async function loadCounts(board) {
    if (countsByBoard.has(board)) return countsByBoard.get(board);
    try {
      const r = await fetch(`/api/annotations/counts?board=${encodeURIComponent(board)}`);
      const d = await r.json();
      countsByBoard.set(board, d.counts || {});
      return d.counts || {};
    } catch (e) { return {}; }
  }
  function invalidateCounts(board) { countsByBoard.delete(board); }

  function attach(root, opts) {
    const { board, onCountChange } = opts;
    let refdes = opts.refdes || null;
    let notes  = [];

    root.classList.add('annotations-panel');
    root.innerHTML = `
      <div class="ann-header">
        <span class="ann-title">📝 Notes</span>
        <span class="ann-count" id="ann-count"></span>
      </div>
      <div id="ann-list"></div>
      <form class="ann-form" id="ann-form" style="display:none;">
        <textarea id="ann-body" placeholder="Add a note about this part…" rows="3" required></textarea>
        <div class="ann-row">
          <input type="text" id="ann-author" placeholder="Your name (optional)" maxlength="80">
          <button type="submit">Save note</button>
        </div>
      </form>
    `;

    const list  = root.querySelector('#ann-list');
    const form  = root.querySelector('#ann-form');
    const cnt   = root.querySelector('#ann-count');
    const body  = root.querySelector('#ann-body');
    const auth  = root.querySelector('#ann-author');

    if (auth) {
      auth.value = localStorage.getItem('amiga.annotations.author') || '';
    }

    async function refresh() {
      if (!refdes) {
        notes = [];
        list.innerHTML = '<div class="ann-empty">Select a refdes (click a part, or use Lookup) to view or add notes.</div>';
        cnt.textContent = '';
        form.style.display = 'none';
        if (onCountChange) onCountChange(0);
        return;
      }
      try {
        const r = await fetch(`/api/annotations?board=${encodeURIComponent(board)}&refdes=${encodeURIComponent(refdes)}`);
        const d = await r.json();
        notes = d.annotations || [];
      } catch (e) { notes = []; }
      render();
      if (onCountChange) onCountChange(notes.length);
    }

    function render() {
      const own = loadOwn();
      cnt.textContent = notes.length ? `${notes.length} on ${refdes}` : `on ${refdes}`;
      form.style.display = 'block';
      if (!notes.length) {
        list.innerHTML = `<div class="ann-empty">No notes on ${esc(refdes)} yet. Be the first.</div>`;
        return;
      }
      list.innerHTML = notes.map(n => {
        const mine = !!own[n.id];
        const author = n.author_name ? esc(n.author_name) : 'anon';
        return `<div class="ann-item">
          <div class="ann-meta">
            <span class="ann-author">${author}</span>
            <span class="ann-ts">${tsLabel(n.created_at)}</span>
            ${mine ? `<button class="ann-del" data-id="${n.id}" title="delete this note">×</button>` : ''}
          </div>
          <div class="ann-body">${esc(n.body)}</div>
        </div>`;
      }).join('');
      list.querySelectorAll('.ann-del').forEach(b => {
        b.addEventListener('click', () => doDelete(parseInt(b.dataset.id, 10)));
      });
    }

    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (!refdes) return;
      const text = body.value.trim();
      if (!text) return;
      const authorName = auth.value.trim();
      if (authorName) localStorage.setItem('amiga.annotations.author', authorName);
      try {
        const r = await fetch('/api/annotations', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ board, refdes, body: text, author_name: authorName || null }),
        });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const created = await r.json();
        rememberOwn(created.id, created.client_token);
        body.value = '';
        invalidateCounts(board);
        await refresh();
      } catch (err) {
        alert(`Saving note failed: ${err.message}`);
      }
    });

    async function doDelete(id) {
      const own = loadOwn();
      const token = own[id];
      if (!token) { alert('This browser does not own that note.'); return; }
      if (!confirm('Delete this note?')) return;
      try {
        const r = await fetch(`/api/annotations/${id}?client_token=${encodeURIComponent(token)}`, { method: 'DELETE' });
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        forgetOwn(id);
        invalidateCounts(board);
        await refresh();
      } catch (err) { alert(`Delete failed: ${err.message}`); }
    }

    refresh();
    return {
      setRefdes(r) { refdes = (r || '').toUpperCase() || null; refresh(); },
      refresh,
    };
  }

  return { attach, loadCounts, invalidateCounts };
})();
