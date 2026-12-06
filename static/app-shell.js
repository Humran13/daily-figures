/*
 * Shared authenticated application shell — the one place role-aware
 * landing pages, the consistent header (branding/identity/Home/Back/
 * Logout), and the two navigation contexts (reporting vs operational) are
 * implemented, loaded identically by every primary page (see each page's
 * <script src="/app-shell.js" defer>, placed after that page's own
 * <script> block so window.applyBranding already exists by the time this
 * runs). Never duplicated per page — see Stage 6's "shared implementation"
 * requirement.
 *
 * Runs fully independently of each page's own boot()/init() — it does its
 * own /api/session and /api/feature-flags reads (the same endpoints every
 * page already calls) and renders into two placeholder elements every
 * primary page provides: #appIdentityBar and #appRoleNav. It never
 * touches a page's own internal tabs/content — those keep working exactly
 * as before.
 *
 * Does nothing at all when there is no authenticated session (e.g. the
 * login screen on "/") — both placeholders are simply left empty.
 */
(function () {
  'use strict';

  var ROLE_LABELS = {
    super_admin: 'Super Administrator',
    manager: 'Manager',
    accountant: 'Accountant',
    operator: 'Operator',
    viewer: 'Viewer',
  };

  var BREADCRUMB_KEY = 'appNavStack';
  var BREADCRUMB_MAX = 20;

  function enabled(flags, key) {
    return flags[key] !== false; // a module with no row yet defaults to enabled, same as the backend
  }

  // A login scoped to a non-default section always lands inside that
  // section (mirrors the section branch of webapp/routes/pages.py's
  // first_authorized_page()). Kept out of resolveLanding() so the
  // role/flag landing chain stays a single mirrored copy.
  function sectionLanding(activeSection) {
    if (activeSection === 'sales') return '/sales.html';
    if (activeSection === 'spare_parts') return '/spare-parts.html';
    if (activeSection === 'security') return '/security.html';
    return null;
  }

  // Mirrors webapp/routes/pages.py's first_authorized_page() exactly —
  // keep the two in sync if either changes.
  function resolveLanding(role, flags) {
    if (role === 'operator') {
      if (enabled(flags, 'dispatch')) return '/dispatch.html?tab=new';
      if (enabled(flags, 'returns')) return '/returns.html?tab=new';
      if (enabled(flags, 'production')) return '/production.html?tab=new';
      return '/dispatch.html?tab=new';
    }
    if (role === 'salesperson') return '/sales.html';
    if (enabled(flags, 'dashboard')) return '/dashboard.html';
    if (enabled(flags, 'daily_figures')) return '/';
    if (enabled(flags, 'history_exports')) return '/history.html';
    return '/dashboard.html';
  }

  function currentPageKey() {
    var path = location.pathname;
    if (path === '/' || path === '/index.html') return 'daily_figures';
    if (path === '/dispatch.html') return 'dispatch';
    if (path === '/returns.html') return 'returns';
    if (path === '/production.html') return 'production';
    if (path === '/history.html') return 'history_exports';
    if (path === '/dashboard.html') return 'dashboard';
    if (path === '/admin.html') return 'admin';
    if (path === '/sales.html') return 'sales';
    if (path === '/reset-daily-values.html') return 'reset_daily_values';
    if (path === '/requests.html') return 'requests';
    return null;
  }

  var OPERATIONAL_PAGES = ['dispatch', 'returns', 'production'];

  // ---------- breadcrumb-based Back (never relies on document.referrer —
  // that's the exact "open redirect from an external referrer" risk the
  // spec calls out; this only ever navigates to a page THIS app itself
  // already recorded visiting, so an external site can never be the
  // target). Uses sessionStorage rather than browser history.back()
  // specifically so it also works predictably inside an installed
  // standalone PWA window. ----------
  function pushBreadcrumb() {
    try {
      var stack = JSON.parse(sessionStorage.getItem(BREADCRUMB_KEY) || '[]');
      var current = location.pathname + location.search;
      if (stack[stack.length - 1] !== current) stack.push(current);
      if (stack.length > BREADCRUMB_MAX) stack = stack.slice(-BREADCRUMB_MAX);
      sessionStorage.setItem(BREADCRUMB_KEY, JSON.stringify(stack));
    } catch (e) { /* private browsing / storage disabled — Back just falls back to Home */ }
  }

  function goBack(homeHref) {
    try {
      var stack = JSON.parse(sessionStorage.getItem(BREADCRUMB_KEY) || '[]');
      stack.pop(); // this page
      var prev = stack.pop(); // the page before it
      if (prev) {
        sessionStorage.setItem(BREADCRUMB_KEY, JSON.stringify(stack));
        location.href = prev;
        return;
      }
    } catch (e) { /* fall through to Home */ }
    location.href = homeHref;
  }

  // ---------- styles ----------
  // Deliberately NOT injected here — static/app-shell.css is a real
  // <link rel="stylesheet"> loaded from every page's own <head> (see
  // static/*.html), so the header/nav this file builds is already styled
  // the instant it's inserted into the DOM. A JS-injected <style> tag can
  // only run after this script itself has loaded and executed, which is
  // exactly what caused the unstyled "flash" this file used to have.

  function navLink(item, activeKey, pendingCount) {
    var isActive = item.key === activeKey;
    var a = document.createElement('a');
    a.href = item.href;
    a.textContent = item.label;
    if (isActive) {
      a.setAttribute('aria-current', 'page');
      a.classList.add('ash-active');
    }
    // Red pending-request count badge — item.badge marks which nav entry
    // wants one (currently only 'requests'); zero/undefined never renders
    // one at all, matching "badge disappears when count reaches zero".
    if (item.badge === 'pendingRequests' && pendingCount) {
      var badge = document.createElement('span');
      badge.className = 'ash-badge';
      badge.textContent = String(pendingCount);
      a.appendChild(badge);
    }
    return a;
  }

  // ---------- reporting nav (Dashboard/Daily Figures/History/[Operations]/[Admin]) ----------
  function reportingNavItems(role, flags) {
    var items = [];
    if (enabled(flags, 'dashboard')) items.push({ key: 'dashboard', label: 'Dashboard', href: '/dashboard.html' });
    if ((role === 'manager' || role === 'super_admin') && enabled(flags, 'dispatch')) {
      items.push({ key: 'operations', label: 'Operations', href: '/dispatch.html' });
    }
    if (enabled(flags, 'daily_figures')) items.push({ key: 'daily_figures', label: 'Daily Figures', href: '/' });
    if (enabled(flags, 'history_exports')) items.push({ key: 'history_exports', label: 'History & Exports', href: '/history.html' });
    // Full targeted Operator correction/void/requests/notification
    // package: Reset Daily Values is now Super-Administrator ONLY —
    // Manager no longer sees or reaches this capability at all (tightened
    // from the prior Manager-or-Super-Administrator rule; enforced
    // server-side too, see webapp/routes/daily_reset.py).
    if (role === 'super_admin' && enabled(flags, 'daily_figures')) {
      items.push({ key: 'reset_daily_values', label: 'Reset Daily Values', href: '/reset-daily-values.html' });
    }
    if (role === 'manager' || role === 'super_admin' || role === 'accountant') {
      items.push({ key: 'requests', label: 'Requests', href: '/requests.html', badge: 'pendingRequests' });
    }
    if (role === 'super_admin') items.push({ key: 'admin', label: 'Admin', href: '/admin.html' });
    return items;
  }

  // ---------- operational switcher (Dispatch/Returns/Production) ----------
  function operationalNavItems(flags) {
    var items = [];
    if (enabled(flags, 'dispatch')) items.push({ key: 'dispatch', label: 'Dispatch', href: '/dispatch.html' });
    if (enabled(flags, 'returns')) items.push({ key: 'returns', label: 'Returns', href: '/returns.html' });
    if (enabled(flags, 'production')) items.push({ key: 'production', label: 'Production', href: '/production.html' });
    return items;
  }

  function reviewLinkItems(flags) {
    var items = [];
    if (enabled(flags, 'daily_figures')) items.push({ key: 'daily_figures', label: 'Daily Figures', href: '/' });
    if (enabled(flags, 'history_exports')) items.push({ key: 'history_exports', label: 'History & Exports', href: '/history.html' });
    return items;
  }

  function renderNav(container, role, flags, pageKey, pendingCount) {
    container.innerHTML = '';
    container.setAttribute('aria-label', 'Primary');
    var nav = document.createElement('nav');
    nav.className = 'ash-nav';

    if (pageKey === 'sales') {
      var salesNav = [
        { key: 'sales', label: 'Daily Sales', href: '/sales.html#daily' },
        { key: 'sales_debtors', label: 'Debtors', href: '/sales.html#debtors' },
      ];
      // Drivers get the two working tabs only; reconciliation stays a
      // Manager/accountant review view (the API keeps its own checks).
      if (role !== 'operator') salesNav.push({ key: 'sales_history', label: 'Reconciliation', href: '/sales.html#history' });
      salesNav.forEach(function (item) { nav.appendChild(navLink(item, pageKey)); });
      if (role === 'super_admin') nav.appendChild(navLink({ key: 'admin', label: 'Admin', href: '/admin.html' }, pageKey));
    } else if (role === 'operator') {
      // Operators get a single, unchanging navigation frame everywhere
      // they can reach: the three data-entry books, plus review-only
      // links to Daily Figures/History & Exports, visually separated
      // rather than mixed into one row. Operator never sees the Requests
      // badge — pendingCount is simply never passed for this branch.
      operationalNavItems(flags).forEach(function (item) {
        nav.appendChild(navLink(item, pageKey));
      });
      var review = reviewLinkItems(flags);
      if (review.length) {
        var group = document.createElement('span');
        group.className = 'ash-review-group';
        var label = document.createElement('span');
        label.className = 'ash-review-label';
        label.textContent = 'Review';
        group.appendChild(label);
        review.forEach(function (item) { group.appendChild(navLink(item, pageKey)); });
        nav.appendChild(group);
      }
    } else if (OPERATIONAL_PAGES.indexOf(pageKey) !== -1) {
      // Manager/Super Admin/Viewer, while actually on an operational book
      // page: the focused three-item switcher only — Home/Back is the
      // route back to the reporting area, not a crowded combined row.
      operationalNavItems(flags).forEach(function (item) {
        nav.appendChild(navLink(item, pageKey));
      });
    } else {
      reportingNavItems(role, flags).forEach(function (item) {
        nav.appendChild(navLink(item, pageKey, pendingCount));
      });
    }

    if (nav.children.length) container.appendChild(nav);
  }

  function renderIdentityBar(container, user, homeHref) {
    container.innerHTML = '';
    var bar = document.createElement('div');
    bar.className = 'ash-bar';
    bar.setAttribute('role', 'banner');

    var brand = document.createElement('div');
    brand.className = 'ash-brand';
    var logo = document.createElement('img');
    logo.setAttribute('data-brand-logo', '');
    logo.className = 'hidden';
    logo.alt = '';
    // A logo_url that 404s or otherwise fails to load must fall back to
    // the text-only company name (already rendered alongside it) rather
    // than leaving a broken-image glyph in its place.
    logo.addEventListener('error', function () { logo.classList.add('hidden'); });
    var name = document.createElement('span');
    name.setAttribute('data-brand-name', '');
    brand.appendChild(logo);
    brand.appendChild(name);

    var identity = document.createElement('span');
    identity.className = 'ash-identity';
    var roleLabel = ROLE_LABELS[user.role] || user.role;
    identity.innerHTML = escapeHtml(user.username) + ' <span class="ash-role">· ' + escapeHtml(roleLabel) + '</span>';

    var actions = document.createElement('div');
    actions.className = 'ash-actions';

    var backBtn = document.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'ash-btn';
    backBtn.textContent = 'Back';
    backBtn.addEventListener('click', function () { goBack(homeHref); });

    var homeBtn = document.createElement('button');
    homeBtn.type = 'button';
    homeBtn.className = 'ash-btn';
    homeBtn.textContent = 'Home';
    homeBtn.addEventListener('click', function () { location.href = homeHref; });

    var logoutBtn = document.createElement('button');
    logoutBtn.type = 'button';
    logoutBtn.className = 'ash-btn ash-logout';
    logoutBtn.textContent = 'Log out';
    logoutBtn.addEventListener('click', async function () {
      try { await fetch('/api/logout', { method: 'POST' }); } catch (e) { /* still redirect below either way */ }
      location.href = '/';
    });

    actions.appendChild(backBtn);
    actions.appendChild(homeBtn);
    actions.appendChild(logoutBtn);

    bar.appendChild(brand);
    bar.appendChild(identity);
    bar.appendChild(actions);
    container.appendChild(bar);
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  async function apiGet(path) {
    var res = await fetch(path);
    if (res.status === 401) return null;
    return res.json().catch(function () { return null; });
  }

  // Shown once per superseded session (a second device/login bumping this
  // user's session_version — see webapp/auth.py's _session_diagnosis()) —
  // guarded by sessionStorage so navigating through several pages after
  // being signed out doesn't re-alert on every single one.
  var SUPERSEDED_ALERT_KEY = 'appSessionSupersededShown';
  var LOGIN_MESSAGE_KEY = 'appLoginMessage';
  function warnSessionSuperseded(message) {
    var text = message || 'You were signed out because this account was signed in on another device.';
    try {
      sessionStorage.setItem(SUPERSEDED_ALERT_KEY, '1');
      sessionStorage.setItem(LOGIN_MESSAGE_KEY, text);
    } catch (e) { /* private browsing / storage disabled — still show it once this load */ }
    if (location.pathname === '/' || location.pathname === '/index.html') {
      var loginError = document.getElementById('loginErr');
      if (loginError) loginError.textContent = text;
      return;
    }
    location.replace('/');
  }

  // Return any protected page to the normal login screen on the first API
  // request rejected because its session expired or was superseded.
  var nativeFetch = window.fetch.bind(window);
  window.fetch = async function () {
    var response = await nativeFetch.apply(window, arguments);
    var onLoginPage = location.pathname === '/' || location.pathname === '/index.html';
    if (response.status === 401 && !onLoginPage) {
      var body = null;
      try { body = await response.clone().json(); } catch (e) { /* non-JSON 401 */ }
      if (body && body.session_superseded) warnSessionSuperseded(body.error || body.message);
      else location.replace('/');
    }
    return response;
  };

  // ---------- PWA app-icon badge (Badging API) ----------
  // Standards-based, NOT assumed to be identical across iOS/Android/
  // Desktop — feature-detected every call, and every call is wrapped so
  // an unsupported/throwing implementation can never break the rest of
  // page boot. The in-nav red badge above is the guaranteed fallback
  // regardless of whether this API exists or does anything at all here.
  function setAppIconBadge(count) {
    try {
      if (!('setAppBadge' in navigator)) return;
      if (count > 0) {
        navigator.setAppBadge(count).catch(function () { /* unsupported/denied — silently ignored */ });
      } else if ('clearAppBadge' in navigator) {
        navigator.clearAppBadge().catch(function () { /* unsupported/denied — silently ignored */ });
      }
    } catch (e) { /* never let badge support (or its absence) break page boot */ }
  }

  var AppShell = {
    resolveLanding: resolveLanding,
    currentPageKey: currentPageKey,
    user: null,
    flags: {},
    pendingRequestCount: 0,
  };

  async function render() {
    var identityContainer = document.getElementById('appIdentityBar');
    var navContainer = document.getElementById('appRoleNav');
    if (!identityContainer && !navContainer) return; // page doesn't opt into the shared shell

    var session = await apiGet('/api/session');
    if (!session || !session.authed || !session.user) {
      AppShell.user = null;
      if (session && session.session_superseded) warnSessionSuperseded(session.message);
      return; // login screen, an expired session, or a superseded one — nothing to render
    }
    AppShell.user = session.user;

    var flagsData = await apiGet('/api/feature-flags');
    var flags = {};
    (Array.isArray(flagsData) ? flagsData : []).forEach(function (f) { flags[f.module_key] = f.enabled; });
    AppShell.flags = flags;

    var homeHref = resolveLanding(session.user.role, flags);
    homeHref = sectionLanding(session.active_section) || homeHref;
    var pageKey = currentPageKey();

    // Pending correction-request count — Manager/Super Admin only (the
    // backend route itself is also role-gated; this is purely "who do we
    // even bother asking"). Drives both the in-nav red badge (the
    // guaranteed fallback) and the PWA app-icon badge where the platform
    // supports it (see setAppIconBadge() below) — same authoritative
    // backend number for both, never guessed from visible rows.
    var pendingCount = 0;
    if (session.user.role === 'manager' || session.user.role === 'super_admin' || session.user.role === 'accountant') {
      var pendingData = await apiGet('/api/correction-requests/pending-count');
      pendingCount = (pendingData && typeof pendingData.count === 'number') ? pendingData.count : 0;
    }
    AppShell.pendingRequestCount = pendingCount;
    setAppIconBadge(pendingCount);

    if (identityContainer) renderIdentityBar(identityContainer, session.user, homeHref);
    if (navContainer) renderNav(navContainer, session.user.role, flags, pageKey, pendingCount);

    // The page's own applyBranding() (already defined identically on every
    // page) already targets every [data-brand-name]/[data-brand-logo]
    // element in the document — calling it again now that the identity
    // bar's own copies of those exist is enough to brand them too, with
    // zero branding-fetch logic duplicated here.
    if (typeof window.applyBranding === 'function') {
      try { window.applyBranding(); } catch (e) { /* branding is cosmetic */ }
    }

    pushBreadcrumb();
  }

  AppShell.refresh = render;
  window.AppShell = AppShell;

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', render);
  } else {
    render();
  }
})();
