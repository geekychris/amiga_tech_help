/* viewer/auth-bar.js
 *
 * Tiny self-mounting widget that puts the logged-in user's identity in
 * the top-right of every page header, with a logout link. Mounts into
 * the first <header> element it finds.
 *
 * Also fetches /api/features once and exposes window.AmigaFeatures.has(name)
 * so the UI can hide / show tabs based on flags the admin toggled.
 */
(function () {
  'use strict';
  if (window.AmigaAuth) return;   // already loaded
  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[c]);

  // We avoid editing every header by hand. Append CSS once.
  const css = document.createElement('style');
  css.textContent = `
    .auth-bar { margin-left:auto; display:flex; gap:8px; align-items:center;
                font-size:12px; color:#888; }
    .auth-bar a, .auth-bar button {
      color: #6cf; text-decoration: none; background: transparent; border: 0;
      cursor: pointer; padding: 2px 6px; font-size: 12px;
    }
    .auth-bar a:hover, .auth-bar button:hover { color: #9df; text-decoration: underline; }
    .auth-bar .me { color: #cdd; }
    .auth-bar .admin-tag {
      background: #322; color: #fc6; border-radius:99px; padding: 0 6px;
      font-size: 10px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em;
    }
  `;
  document.head.appendChild(css);

  // Mount on first <header>. Some pages have multiple headers; the
  // app one is always first.
  function mount(user) {
    const header = document.querySelector('header');
    if (!header) return;
    if (header.querySelector('.auth-bar')) return;
    const bar = document.createElement('span');
    bar.className = 'auth-bar';
    if (user) {
      bar.innerHTML = `
        <span class="me">${esc(user.display_name || user.username)}</span>
        ${user.is_admin ? '<span class="admin-tag">admin</span>' : ''}
        ${user.is_admin ? '<a href="/viewer/admin.html">Admin</a>' : ''}
        <a href="#" id="auth-logout">Sign out</a>
      `;
    } else {
      bar.innerHTML = `<a href="/viewer/login.html">Sign in</a>`;
    }
    header.appendChild(bar);
    const logout = bar.querySelector('#auth-logout');
    if (logout) logout.addEventListener('click', async (e) => {
      e.preventDefault();
      await fetch('/api/auth/logout', { method: 'POST' });
      location.href = '/viewer/login.html';
    });
  }

  let features = {};
  window.AmigaFeatures = {
    has(name) {
      // Default to TRUE if features haven't loaded yet, so the UI doesn't
      // flash-hide everything during the initial fetch.
      if (Object.keys(features).length === 0) return true;
      return !!features[name];
    },
    refresh,
  };

  async function refresh() {
    try {
      const r = await fetch('/api/features');
      if (r.ok) { const d = await r.json(); features = d.flags || {}; }
    } catch (e) { /* keep current */ }
  }

  async function init() {
    let me = null;
    try {
      const r = await fetch('/api/auth/whoami');
      if (r.ok) {
        const d = await r.json();
        if (d.authenticated) me = d.user;
      }
    } catch (e) { /* fall through */ }
    mount(me);
    if (me) refresh();
  }

  window.AmigaAuth = { init, mount, refresh };
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else { init(); }
})();
