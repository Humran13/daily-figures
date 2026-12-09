/* Security → Attendance. Server-authoritative: every number shown here comes from
   /api/security/attendance/* (the single calculation layer); this file only renders. */
(function () {
  'use strict';
  var API = '/api/security/attendance';
  var ROLE_LABELS = {super_admin: 'Super Administrator', manager: 'Manager', operator: 'Operator',
                     viewer: 'Viewer', accountant: 'Accountant', salesperson: 'Sales Person'};
  var session = null;
  var canWrite = false;
  var overviewRows = [];
  var sortKey = 'name', sortDir = 1;
  var employees = [];
  var pickedFiles = [];

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }
  function flash(msg, kind) {
    var el = $('flash');
    el.textContent = msg;
    el.className = 'flash no-print ' + (kind === 'err' ? 'err' : 'ok');
    clearTimeout(flash.t);
    flash.t = setTimeout(function () { el.classList.add('hidden'); }, 7000);
  }
  async function api(path, opts) {
    var res = await fetch(API + path, opts);
    var data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (res.status === 403 && data && data.error === 'forbidden_section') { window.location.href = '/'; }  // grant revoked mid-session
    return {ok: res.ok, status: res.status, data: data || {}};
  }

  /* ---------- shell / tabs ---------- */
  function renderIdentity() {
    $('identityBar').innerHTML =
      '<span class="who">' + esc(session.user.username) + '</span>' +
      '<span class="role">' + esc(ROLE_LABELS[session.user.role] || session.user.role) + '</span>' +
      '<span class="brand">SECURITY</span>' +
      '<button type="button" id="changeSection">Change Section</button>';
    $('changeSection').addEventListener('click', async function () {
      await fetch('/api/logout', {method: 'POST'});
      window.location.href = '/';
    });
  }
  var loaded = {};
  function showTab() {
    var tab = (location.hash || '#dashboard').slice(1);
    if (!document.getElementById('tab-' + tab)) tab = 'dashboard';
    document.querySelectorAll('.tab').forEach(function (s) { s.classList.add('hidden'); });
    $('tab-' + tab).classList.remove('hidden');
    document.querySelectorAll('#tabs a').forEach(function (a) { a.classList.toggle('active', a.dataset.tab === tab); });
    if (tab === 'dashboard') loadDashboard();
    if (tab === 'reports') initReports();
    if (tab === 'employees') loadEmployees();
    if (tab === 'history') loadHistory();
    if (tab === 'settings') loadSettings();
    if (tab === 'import') $('analyseBtn').disabled = !canWrite;
  }

  /* ---------- dashboard ---------- */
  async function loadDashboard() {
    var r = await api('/summary');
    var s = r.data;
    function card(n, l, cls) { return '<div class="c"><div class="n ' + (cls || '') + '">' + esc(n) + '</div><div class="l">' + esc(l) + '</div></div>'; }
    $('dashCards').innerHTML = card(s.employees, 'Employees') + card(s.punches, 'Attendance punches') +
      card(s.imports, 'Imports') + card(s.unmatched_ids, 'Unmatched IDs', s.unmatched_ids ? 'red' : '');
    $('dashHint').textContent = s.first_punch_at
      ? 'Imported data covers ' + s.first_punch_at + ' to ' + s.last_punch_at + '.'
      : 'No attendance has been imported yet. Start with Import Attendance.';
  }

  /* ---------- import ---------- */
  function listFiles() {
    var files = [];
    [$('userFile'), $('attFiles')].forEach(function (input) {
      for (var i = 0; i < input.files.length; i++) files.push(input.files[i]);
    });
    return files;
  }
  function buildForm(files) {
    var fd = new FormData();
    files.forEach(function (f) { fd.append('files', f, f.name); });
    return fd;
  }
  function list(items, cls) {
    return items.length ? '<ul class="msgs ' + cls + '">' + items.map(function (m) { return '<li>' + esc(m) + '</li>'; }).join('') + '</ul>' : '';
  }
  async function analyse() {
    pickedFiles = listFiles();
    if (!pickedFiles.length) { flash('Choose at least one file first.', 'err'); return; }
    $('analyseBtn').disabled = true;
    var r = await api('/analyse', {method: 'POST', body: buildForm(pickedFiles)});
    $('analyseBtn').disabled = !canWrite;
    if (!r.ok) { flash(r.data.error || 'Could not analyse the files.', 'err'); return; }
    var p = r.data;
    var kinds = {users: 'Employee file', attendance: 'Attendance log', biometric_template: 'Template (ignored)', unknown: 'Unrecognised'};
    var html = '<div class="card"><h2>Import preview</h2><div class="stats">' +
      stat(p.date_from ? p.date_from + ' to ' + p.date_to : '—', 'Attendance date range') +
      stat(p.employees_in_file, 'Employees in file') + stat(p.punches_read, 'Punches read') +
      stat(p.punches_new, 'New punches to import') + stat(p.duplicates_skipped, 'Duplicates skipped') +
      stat(p.ids_with_punches, 'IDs with punches') + stat(p.known_ids, 'Known employee IDs') +
      stat((p.unmatched_ids || []).length, 'Unmatched IDs') + '</div>';
    html += '<table class="grid stack"><thead><tr><th>File</th><th>Type</th><th class="num">Records</th></tr></thead><tbody>' +
      p.files.map(function (f) {
        return '<tr><td data-label="File">' + esc(f.name) + (f.note ? '<br><span class="hint">' + esc(f.note) + '</span>' : '') +
          '</td><td data-label="Type">' + esc(kinds[f.kind] || f.kind) + '</td><td class="num" data-label="Records">' + esc(f.records) + '</td></tr>';
      }).join('') + '</tbody></table>';
    if ((p.unmatched_ids || []).length) html += '<p class="hint">Unmatched IDs (kept, mappable later under Employees): ' + esc(p.unmatched_ids.join(', ')) + '</p>';
    html += list(p.errors || [], 'err') + list(p.warnings || [], 'warn');
    if (p.error_count > (p.errors || []).length) html += '<p class="hint">…and ' + (p.error_count - p.errors.length) + ' more problems.</p>';
    html += '<div class="actions"><button class="btn btn-primary" id="importBtn" type="button"' + (p.can_import && canWrite ? '' : ' disabled') + '>Import Attendance</button></div></div>';
    $('importPreview').innerHTML = html;
    $('importBtn').addEventListener('click', doImport);
  }
  function stat(v, l) { return '<div><b>' + esc(v) + '</b>' + esc(l) + '</div>'; }
  async function doImport() {
    $('importBtn').disabled = true;
    var r = await api('/import', {method: 'POST', body: buildForm(pickedFiles)});
    if (!r.ok) { flash(r.data.error || 'Import failed. Nothing was imported.', 'err'); $('importBtn').disabled = false; return; }
    var b = r.data;
    flash('Imported ' + b.punches_imported + ' punches; ' + b.duplicates_skipped + ' duplicates skipped' +
      (b.unmatched_ids.length ? '; ' + b.unmatched_ids.length + ' unmatched ID(s).' : '.'), 'ok');
    $('importPreview').innerHTML = '';
    $('userFile').value = ''; $('attFiles').value = ''; pickedFiles = [];
    loaded.months = false;
  }

  /* ---------- reports ---------- */
  async function initReports() {
    refreshRulesLine();
    if (!loaded.months) {
      var m = await api('/months');
      var months = Array.isArray(m.data) ? m.data : [];
      var names = ['January','February','March','April','May','June','July','August','September','October','November','December'];
      $('monthSelect').innerHTML = months.map(function (v) {
        var p = v.split('-');
        return '<option value="' + esc(v) + '">' + names[+p[1] - 1] + ' ' + p[0] + '</option>';
      }).join('') + '<option value="__range">Custom date range…</option>';
      loaded.months = true;
      var e = await api('/employees');
      employees = e.data.employees || [];
      renderEmpSelect();
      if (months.length) loadOverview();
      else $('overview').innerHTML = '<p class="hint">No attendance imported yet.</p>';
    }
  }
  function periodQuery() {
    var v = $('monthSelect').value;
    if (v === '__range') return 'date_from=' + encodeURIComponent($('dateFrom').value) + '&date_to=' + encodeURIComponent($('dateTo').value);
    return 'month=' + encodeURIComponent(v);
  }
  // The server validates shift/sort; the page only passes the chosen values along.
  function viewQuery() { return 'shift=' + encodeURIComponent($('shiftSelect').value) + '&sort=' + encodeURIComponent($('sortSelect').value); }
  var exportView = '', overviewWithout = 'Days without records', overviewShift = 'all';
  function emptyMessage(shift) {
    if (shift === 'day') return 'No employees have Day Shift attendance records for this period.';
    if (shift === 'night') return 'No employees have Night Shift attendance records for this period.';
    return 'No employees match.';
  }
  function renderEmpSelect() {
    var q = $('empSearch').value.trim().toLowerCase();
    var cur = $('empSelect').value;
    var list = employees.filter(function (e) { return !q || e.name.toLowerCase().indexOf(q) >= 0 || e.user_id.toLowerCase().indexOf(q) >= 0; });
    $('empSelect').innerHTML = '<option value="">All Employees</option>' + list.map(function (e) {
      return '<option value="' + esc(e.user_id) + '">' + esc(e.name) + ' (ID ' + esc(e.user_id) + ')</option>';
    }).join('');
    if (cur && list.some(function (e) { return e.user_id === cur; })) $('empSelect').value = cur;
  }
  async function loadOverview() {
    var r = await api('/overview?' + periodQuery() + '&shift=' + encodeURIComponent($('shiftSelect').value));
    if (!r.ok) { $('overview').innerHTML = '<p class="msgs err">' + esc(r.data.error || 'Could not load.') + '</p>'; return; }
    overviewRows = r.data.rows || [];
    var sf = r.data.shift_filter || {value: 'all', label: 'All Shifts'};
    overviewShift = sf.value;
    overviewWithout = sf.value === 'all' ? 'Days without records' : 'Days without ' + sf.label + ' records';
    $('overviewTitle').textContent = 'All employees — ' + (sf.value !== 'all' ? sf.label + ' — ' : '') + (r.data.period.title || '') + (r.data.period.range_label ? ' (' + r.data.period.range_label + ')' : '');
    renderOverview();
  }
  function renderOverview() {
    var q = $('empSearch').value.trim().toLowerCase();
    var rows = overviewRows.filter(function (r) { return !q || r.name.toLowerCase().indexOf(q) >= 0 || r.user_id.toLowerCase().indexOf(q) >= 0; });
    rows.sort(function (a, b) {
      var x = a[sortKey], y = b[sortKey];
      if (sortKey === 'user_id') { x = +x; y = +y; if (isNaN(x) || isNaN(y)) { x = a.user_id; y = b.user_id; } }
      if (typeof x === 'string') { x = x.toLowerCase(); y = y.toLowerCase(); }
      return (x < y ? -1 : x > y ? 1 : 0) * sortDir;
    });
    var cols = [['user_id', 'User ID'], ['name', 'Employee'], ['days_with_records', 'Days with records'],
                ['days_without_records', overviewWithout], ['on_time', 'On-time'], ['late', 'Late'], ['total_punches', 'Total punches']];
    $('overview').innerHTML = '<table class="grid stack"><thead><tr>' + cols.map(function (c) {
      return '<th class="sort" data-sort="' + c[0] + '">' + c[1] + (sortKey === c[0] ? (sortDir > 0 ? ' ▲' : ' ▼') : '') + '</th>';
    }).join('') + '<th></th></tr></thead><tbody>' + (rows.length ? rows.map(function (r) {
      return '<tr><td data-label="User ID">' + esc(r.user_id) + '</td><td data-label="Employee">' + esc(r.name) +
        (r.matched ? '' : ' <span class="pill warn">unmatched</span>') + '</td>' +
        '<td class="num" data-label="Days with records">' + r.days_with_records + '</td><td class="num" data-label="' + esc(overviewWithout) + '">' + r.days_without_records +
        '</td><td class="num" data-label="On-time">' + r.on_time + '</td><td class="num" data-label="Late">' + r.late +
        '</td><td class="num" data-label="Total punches">' + r.total_punches + '</td>' +
        '<td><button class="btn" type="button" data-view="' + esc(r.user_id) + '">View report</button></td></tr>';
    }).join('') : '<tr><td colspan="8">' + esc(overviewRows.length ? 'No employees match.' : emptyMessage(overviewShift)) + '</td></tr>') + '</tbody></table>';
    $('overview').querySelectorAll('[data-sort]').forEach(function (th) {
      th.addEventListener('click', function () {
        var k = th.dataset.sort;
        if (sortKey === k) sortDir = -sortDir; else { sortKey = k; sortDir = 1; }
        renderOverview();
      });
    });
    $('overview').querySelectorAll('[data-view]').forEach(function (b) {
      b.addEventListener('click', function () { $('empSelect').value = b.dataset.view; showReports(b.dataset.view); });
    });
  }
  var exportUserId = '';
  function exportLinks(userId) {
    exportUserId = userId || '';
    $('exportBar').classList.remove('hidden');
  }
  // Fetch + blob (never a bare link): a failed export must show a message, not a raw JSON page.
  async function download(fmt, button) {
    var q = periodQuery() + '&' + exportView + (exportUserId ? '&user_id=' + encodeURIComponent(exportUserId) : '');
    button.disabled = true;
    try {
      var res = await fetch(API + '/report.' + fmt + '?' + q);
      if (!res.ok) {
        var err = {};
        try { err = await res.json(); } catch (e) {}
        flash(err.error || 'Could not export the report.', 'err');
        return;
      }
      var blob = await res.blob();
      var m = /filename=([^;]+)/.exec(res.headers.get('Content-Disposition') || '');
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = m ? m[1] : 'attendance.' + fmt;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 5000);
    } finally { button.disabled = false; }
  }
  async function showReports(userId) {
    exportView = viewQuery();
    var r = await api('/report?' + periodQuery() + '&' + exportView + (userId ? '&user_id=' + encodeURIComponent(userId) : ''));
    if (!r.ok) { flash(r.data.error || 'Could not build the report.', 'err'); return; }
    exportLinks(userId);
    var reports = r.data.reports || [];
    $('reportPreview').innerHTML = reports.map(renderReport).join('') ||
      '<p class="hint">' + esc(emptyMessage($('shiftSelect').value) === 'No employees match.' ? 'No employees to report.' : emptyMessage($('shiftSelect').value)) + '</p>';
    flash(reports.length === 1 ? 'Report ready.' : reports.length + ' employee reports ready — scroll, print or export.', 'ok');
    $('reportPreview').scrollIntoView({behavior: 'smooth', block: 'start'});
  }
  function renderReport(r) {
    var s = r.summary;
    function times(a) { return a.length ? a.map(esc).join('<br>') : '-'; }
    var rows = r.days.map(function (d) {
      var arr = d.arrival ? '<span class="' + (d.arrival === 'On time' ? 'ot' : 'lt') + '">' + esc(d.arrival) + '</span>' : '-';
      return '<tr><td>' + esc(d.date_label) + '</td><td>' + esc(d.weekday) + '</td>' +
        '<td class="shift ' + (d.shift ? '' : 'dim') + '">' + esc(d.shift || '-') + '</td>' +
        '<td class="' + (d.check_in.length ? '' : 'dim') + '">' + times(d.check_in) + '</td>' +
        '<td class="' + (d.check_out.length ? '' : 'dim') + '">' + times(d.check_out) + '</td>' +
        '<td class="arr ' + (d.arrival ? '' : 'dim') + '">' + arr + '</td><td class="note">' + esc(d.note_text) + '</td></tr>';
    }).join('');
    return '<article class="sr"><div class="kicker">' + esc(r.kicker) + '</div><div class="name">' + esc(r.employee.name) + '</div>' +
      '<div class="meta">' + esc(r.meta_line) + '</div>' +
      '<div class="rules">Attendance rules: ' + esc(r.rules.day_text) + ' | ' + esc(r.rules.night_text) + '</div><div class="sum">' +
      '<div><b>' + s.days_with_records + '</b>Days with records</div><div><b>' + s.days_without_records + '</b>' + esc(r.labels.days_without_records) + '</div>' +
      '<div><b class="green">' + s.on_time + '</b>On-time check-ins</div><div><b class="red">' + s.late + '</b>Late check-ins</div>' +
      '<div><b>' + s.total_punches + '</b>Total punches</div></div>' +
      '<div class="sr-scroll"><table><thead><tr><th>Work date</th><th>Day</th><th>Shift</th><th>Check in</th><th>Check out</th><th>Arrival</th><th>Record note</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="7" class="dim">' + esc(r.empty_message || 'No attendance data has been imported for this period.') + '</td></tr>') + '</tbody></table></div>' +
      '<div class="foot-h">Reading the records</div><div class="foot">' + esc(r.footnote) + '</div>' +
      '<div class="pagefoot">Employee attendance | Extracted from supplied biometric logs</div></article>';
  }

  /* ---------- employees ---------- */
  async function loadEmployees() {
    var q = $('empListSearch').value.trim();
    var r = await api('/employees?q=' + encodeURIComponent(q));
    var list = r.data.employees || [];
    var unmatched = r.data.unmatched || [];
    $('unmatchedBox').innerHTML = unmatched.length ? '<div class="card"><h2>Unmatched IDs</h2><p class="hint">These IDs have attendance but no employee name. Their punches are kept; give each a name to resolve it.</p>' +
      unmatched.map(function (u) {
        return '<div class="inline-form" style="margin-bottom:8px"><b>ID ' + esc(u.user_id) + '</b> <span class="hint">' + u.punches + ' punches</span>' +
          (canWrite ? '<input data-map-name="' + esc(u.user_id) + '" placeholder="Employee name" maxlength="120"><button class="btn" type="button" data-map="' + esc(u.user_id) + '">Save name</button>' : '') + '</div>';
      }).join('') + '</div>' : '';
    $('unmatchedBox').querySelectorAll('[data-map]').forEach(function (b) {
      b.addEventListener('click', async function () {
        var uid = b.dataset.map;
        var name = $('unmatchedBox').querySelector('[data-map-name="' + uid + '"]').value;
        var res = await api('/employees', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({user_id: uid, name: name})});
        if (res.ok) { flash('Saved.', 'ok'); loaded.months = false; loadEmployees(); } else flash(res.data.error || 'Could not save.', 'err');
      });
    });
    $('empList').innerHTML = '<table class="grid stack"><thead><tr><th>User ID</th><th>Employee</th><th>First attendance</th><th>Latest attendance</th><th class="num">Punches</th></tr></thead><tbody>' +
      list.filter(function (e) { return e.matched; }).map(function (e) {
        return '<tr><td data-label="User ID">' + esc(e.user_id) + '</td><td data-label="Employee">' + esc(e.name) + '</td><td data-label="First">' + esc(e.first_date || '—') +
          '</td><td data-label="Latest">' + esc(e.last_date || '—') + '</td><td class="num" data-label="Punches">' + e.punches + '</td></tr>';
      }).join('') + '</tbody></table>';
  }

  /* ---------- history ---------- */
  async function loadHistory() {
    var r = await api('/imports');
    var rows = Array.isArray(r.data) ? r.data : [];
    $('historyList').innerHTML = rows.length ? '<table class="grid stack"><thead><tr><th>When</th><th>By</th><th>Files</th><th>Date range</th><th class="num">Imported</th><th class="num">Duplicates</th><th>Unmatched IDs</th><th>Warnings</th></tr></thead><tbody>' +
      rows.map(function (b) {
        return '<tr><td data-label="When">' + esc((b.created_at || '').replace('T', ' ').slice(0, 16)) + '</td><td data-label="By">' + esc(b.uploaded_by || '') +
          '</td><td data-label="Files">' + b.files.map(function (f) { return '<div class="fl">' + esc(f.name) + '<br><span class="hint">' + esc((f.sha256 || '').slice(0, 12)) + '</span></div>'; }).join('') +
          '</td><td data-label="Range">' + esc(b.first_punch_at ? b.first_punch_at.slice(0, 10) + ' – ' + b.last_punch_at.slice(0, 10) : '—') +
          '</td><td class="num" data-label="Imported">' + b.punches_imported + '</td><td class="num" data-label="Duplicates">' + b.duplicates_skipped +
          '</td><td data-label="Unmatched">' + esc((b.unmatched_ids || []).join(', ') || '—') + '</td><td data-label="Warnings">' + esc((b.warnings || []).join(' ') || '—') + '</td></tr>';
      }).join('') + '</tbody></table>' : '<p class="hint">No imports yet.</p>';
  }

  /* ---------- attendance settings ---------- */
  var SETTING_INPUTS = {day_start: 'setDayStart', day_late: 'setDayLate', night_start: 'setNightStart', night_late: 'setNightLate'};
  function hm(v) { return String(v || '').slice(0, 5); }
  function rulesFromForm() {
    var out = {};
    Object.keys(SETTING_INPUTS).forEach(function (k) { out[k] = $(SETTING_INPUTS[k]).value; });
    return out;
  }
  function showRulesSummary() {
    var v = rulesFromForm();
    if (!v.day_start || !v.night_start) { $('settingsSummary').innerHTML = ''; return; }
    $('settingsSummary').innerHTML =
      '<p><b>Day Shift:</b> ' + esc(v.day_start) + ' until before ' + esc(v.night_start) + ', late after ' + esc(v.day_late) + '</p>' +
      '<p><b>Night Shift:</b> ' + esc(v.night_start) + ' until before ' + esc(v.day_start) + ' the following morning, late after ' + esc(v.night_late) + '</p>' +
      '<p class="hint">The shift is decided by the check-in time. A check-in after midnight belongs to the previous evening\'s Night Shift.</p>';
  }
  // Mirrors the server rules for fast feedback only; the server is authoritative and re-validates.
  function settingsProblems(v) {
    var p = [];
    ['day_start', 'day_late', 'night_start', 'night_late'].forEach(function (k) { if (!/^\d\d:\d\d(:\d\d)?$/.test(v[k] || '')) p.push('Enter every time as HH:MM.'); });
    if (p.length) return p.filter(function (m, i) { return p.indexOf(m) === i; });
    if (!(v.day_start < v.night_start)) p.push('Day shift must begin before the night shift begins.');
    if (!(v.day_start <= v.day_late && v.day_late < v.night_start)) p.push('Day late-after time must be at or after the day shift begins and before the night shift begins.');
    if (!(v.night_start <= v.night_late)) p.push('Night late-after time must be at or after the night shift begins and before midnight.');
    return p;
  }
  function showSettingsErrors(list) {
    var box = $('settingsErrors');
    box.innerHTML = (list || []).map(function (m) { return '<li>' + esc(m) + '</li>'; }).join('');
    box.classList.toggle('hidden', !(list && list.length));
  }
  function fillSettings(rules) {
    Object.keys(SETTING_INPUTS).forEach(function (k) { $(SETTING_INPUTS[k]).value = hm(rules[k]); });
    showRulesSummary();
  }
  async function loadSettings() {
    var r = await api('/settings');
    if (r.ok) { fillSettings(r.data); showSettingsErrors([]); }
    else flash(r.data.error || 'Could not load the settings.', 'err');
  }
  async function saveSettings() {
    var v = rulesFromForm();
    var problems = settingsProblems(v);
    showSettingsErrors(problems);
    if (problems.length) return;
    $('saveSettingsBtn').disabled = true;
    var r = await api('/settings', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(v)});
    $('saveSettingsBtn').disabled = false;
    if (!r.ok) { showSettingsErrors(r.data.errors || [r.data.error || 'Could not save.']); return; }
    fillSettings(r.data);
    flash('Attendance settings saved. Reports now use the new times.', 'ok');
    refreshRulesLine();
  }
  async function refreshRulesLine() {
    var r = await api('/settings');
    if (r.ok) $('rulesLine').textContent = 'Attendance rules: ' + r.data.day_text + ' | ' + r.data.night_text;
  }

  /* ---------- wiring ---------- */
  async function init() {
    var res = await fetch('/api/session');
    session = await res.json();
    if (!session || !session.authed || session.active_section !== 'security') { window.location.href = '/'; return; }
    // Reaching this page already means the account is authorised for Security (server-checked on every
    // request); that authorisation, not the role name, is what allows import/mapping.
    canWrite = true;
    renderIdentity();
    $('analyseBtn').addEventListener('click', analyse);
    $('saveSettingsBtn').addEventListener('click', saveSettings);
    Object.keys(SETTING_INPUTS).forEach(function (k) { $(SETTING_INPUTS[k]).addEventListener('input', showRulesSummary); });
    $('monthSelect').addEventListener('change', function () {
      $('rangeFields').classList.toggle('hidden', $('monthSelect').value !== '__range');
      if ($('monthSelect').value !== '__range') loadOverview();
    });
    ['dateFrom', 'dateTo'].forEach(function (id) { $(id).addEventListener('change', function () { if ($('dateFrom').value && $('dateTo').value) loadOverview(); }); });
    ['shiftSelect', 'sortSelect'].forEach(function (id) { $(id).addEventListener('change', loadOverview); });
    $('empSearch').addEventListener('input', function () { renderEmpSelect(); renderOverview(); });
    $('previewBtn').addEventListener('click', function () { showReports($('empSelect').value); });
    $('everyoneBtn').addEventListener('click', function () { $('empSelect').value = ''; showReports(''); });
    $('printBtn').addEventListener('click', function () { window.print(); });
    [['exPdf', 'pdf'], ['exXlsx', 'xlsx'], ['exDocx', 'docx']].forEach(function (p) {
      $(p[0]).addEventListener('click', function () { download(p[1], $(p[0])); });
    });
    $('empListSearch').addEventListener('input', function () { clearTimeout(init.t); init.t = setTimeout(loadEmployees, 200); });
    window.addEventListener('hashchange', showTab);
    showTab();
  }
  init();
})();
