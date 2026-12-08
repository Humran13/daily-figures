/*
 * Security -> Attendance Settings + shift-aware reports. Run against a server
 * seeded by scripts/_security_browser_seed.py (any fresh scratch DB), at
 * 375x812 (default) and 1280x900. Idempotent: it restores the default rules.
 */
const { test, expect } = require('@playwright/test');

function userDat(users) {
  return Buffer.concat(users.map(([id, name], i) => {
    const rec = Buffer.alloc(72);
    rec.writeUInt16LE(i + 1, 0);
    rec.write(name, 11, 'latin1');
    rec[39] = 1;
    rec.write(String(id), 48, 'latin1');
    return rec;
  }));
}
function attlog(rows) {
  return Buffer.from(rows.map(([u, ts, st]) => `${String(u).padStart(9, ' ')}\t${ts}\t1\t${st}\t15\t0\r\n`).join(''));
}
async function login(page, user, section) {
  const res = await page.request.post('/api/login', { data: { username: user, password: 'BrowserPass123', section } });
  expect(res.ok(), await res.text()).toBeTruthy();
}
async function noOverflow(page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
}
async function noOverlap(page, selectors) {
  const boxes = [];
  for (const s of selectors) {
    const b = await page.locator(s).boundingBox();
    expect(b, s).not.toBeNull();
    boxes.push(b);
  }
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
    const a = boxes[i], b = boxes[j];
    const overlap = a.x < b.x + b.width - 1 && b.x < a.x + a.width - 1 && a.y < b.y + b.height - 1 && b.y < a.y + a.height - 1;
    expect(overlap, `${selectors[i]} overlaps ${selectors[j]}`).toBeFalsy();
  }
}
const SET = { start: '#setDayStart', dayLate: '#setDayLate', nightStart: '#setNightStart', nightLate: '#setNightLate' };

async function setRules(page, v) {
  await page.goto('/security.html#settings');
  await page.fill(SET.start, v[0]);
  await page.fill(SET.dayLate, v[1]);
  await page.fill(SET.nightStart, v[2]);
  await page.fill(SET.nightLate, v[3]);
  await page.click('#saveSettingsBtn');
}

test('Attendance Settings: defaults, validation, save, reload, recalculation, report/exports', async ({ page }) => {
  await login(page, 'sec-mgr', 'security');
  await page.goto('/security.html#settings');
  await expect(page.locator('#tabs a[data-tab="settings"]')).toBeVisible();
  await expect(page.locator('#tabs a[data-tab="settings"]')).toHaveText('Attendance Settings');
  await setRules(page, ['05:00', '08:15', '17:30', '18:30']);   // known starting point
  await expect(page.locator('#flash')).toContainText('saved');
  await page.reload();
  await expect(page.locator(SET.start)).toHaveValue('05:00');
  await expect(page.locator(SET.dayLate)).toHaveValue('08:15');
  await expect(page.locator(SET.nightStart)).toHaveValue('17:30');
  await expect(page.locator(SET.nightLate)).toHaveValue('18:30');
  await expect(page.locator('#settingsSummary')).toContainText('Day Shift: 05:00 until before 17:30');
  await expect(page.locator('#settingsSummary')).toContainText('Night Shift: 17:30 until before 05:00 the following morning');
  await noOverflow(page);
  await noOverlap(page, ['#setDayStart', '#setDayLate', '#setNightStart', '#setNightLate', '#saveSettingsBtn']);

  // Invalid combinations are refused with a message and are not persisted.
  await page.fill(SET.dayLate, '18:00');
  await page.click('#saveSettingsBtn');
  await expect(page.locator('#settingsErrors')).toBeVisible();
  await expect(page.locator('#settingsErrors')).toContainText('Day late-after');
  await page.fill(SET.dayLate, '08:15');
  await page.fill(SET.start, '18:00');
  await page.click('#saveSettingsBtn');
  await expect(page.locator('#settingsErrors')).toContainText('Day shift must begin before');
  await page.reload();
  await expect(page.locator(SET.start)).toHaveValue('05:00');
  // A forged request is also refused by the server (frontend checks are not trusted).
  const forged = await page.request.put('/api/security/attendance/settings', { data: { day_start: '18:00', day_late: '08:15', night_start: '17:30', night_late: '18:30' } });
  expect(forged.status()).toBe(400);

  // Import a Day shift, a cross-midnight Night shift and a late Night arrival.
  await page.goto('/security.html#import');
  await page.setInputFiles('#userFile', { name: 'user.dat', mimeType: 'application/octet-stream', buffer: userDat([[31, 'Shift Tester']]) });
  await page.setInputFiles('#attFiles', [{ name: 'CKO_attlog.dat', mimeType: 'application/octet-stream', buffer: attlog([
    [31, '2026-10-12 07:45:00', 0], [31, '2026-10-12 18:00:00', 1],
    [31, '2026-10-14 18:08:02', 0], [31, '2026-10-15 04:58:00', 1],
    [31, '2026-10-20 19:10:00', 0], [31, '2026-10-21 04:50:00', 1],
  ]) }]);
  await page.click('#analyseBtn');
  await expect(page.locator('#importBtn')).toBeEnabled();
  await page.click('#importBtn');
  await expect(page.locator('#flash')).toContainText('Imported');

  await page.goto('/security.html#reports');
  await expect(page.locator('#rulesLine')).toContainText('Day Shift: 05:00-17:30, late after 08:15');
  await expect(page.locator('#rulesLine')).toContainText('Night Shift: 17:30-05:00 next day, late after 18:30');
  await page.selectOption('#monthSelect', '2026-10');
  await page.fill('#empSearch', 'Shift Tester');
  await expect(page.locator('#overview tbody tr')).toHaveCount(1);
  await expect(page.locator('#overview tbody tr')).toContainText('Shift Tester');
  await noOverflow(page);
  await page.locator('#overview [data-view]').first().click();
  await expect(page.locator('.sr')).toHaveCount(1);
  await expect(page.locator('.sr thead')).toContainText('Shift');
  await expect(page.locator('.sr .rules')).toContainText('Night Shift: 17:30-05:00 next day, late after 18:30');
  const rows = page.locator('.sr tbody tr').filter({ hasText: /Night|Day Shift|^.*\bDay\b/ });
  const text = (await page.locator('.sr tbody').innerText()).replace(/\s+/g, ' ');
  expect(text).toContain('12 Oct 2026');
  expect(text).toMatch(/14 Oct 2026 Wed Night 18:08:02 15 Oct 04:58:00 On time/);   // cross-midnight, on time (17:30-18:30)
  expect(text).toMatch(/12 Oct 2026 Mon Day 07:45:00 18:00:00 On time/);              // 18:00 checkout stays Day
  expect(text).toMatch(/20 Oct 2026 Tue Night 19:10:00 21 Oct 04:50:00 Late/);
  await noOverflow(page);
  for (const id of ['#exPdf', '#exXlsx', '#exDocx', '#printBtn']) await expect(page.locator(id)).toBeVisible();
  await noOverlap(page, ['#exPdf', '#exXlsx', '#exDocx', '#printBtn']);

  // Move the Night late cutoff: the same raw punch is now on time (no re-import).
  await setRules(page, ['05:00', '08:15', '17:30', '19:30']);
  await expect(page.locator('#flash')).toContainText('saved');
  await page.reload();
  await expect(page.locator(SET.nightLate)).toHaveValue('19:30');
  await page.goto('/security.html#reports');
  await page.selectOption('#monthSelect', '2026-10');
  await page.fill('#empSearch', 'Shift Tester');
  await page.locator('#overview [data-view]').first().click();
  const after = (await page.locator('.sr tbody').innerText()).replace(/\s+/g, ' ');
  expect(after).toMatch(/20 Oct 2026 Tue Night 19:10:00 21 Oct 04:50:00 On time/);
  await expect(page.locator('.sr .rules')).toContainText('late after 19:30');

  // All Employees stays usable and the export downloads still work.
  await page.fill('#empSearch', '');
  await page.click('#everyoneBtn');
  await expect(page.locator('.sr').first()).toBeVisible();
  const [download] = await Promise.all([page.waitForEvent('download'), page.click('#exPdf')]);
  expect(download.suggestedFilename()).toMatch(/\.pdf$/);
  await noOverflow(page);

  // Other Security tabs still work.
  for (const tab of ['dashboard', 'import', 'reports', 'employees', 'history', 'settings']) {
    await page.goto('/security.html#' + tab);
    await expect(page.locator('#tab-' + tab)).toBeVisible();
    await noOverflow(page);
  }
  await setRules(page, ['05:00', '08:15', '17:30', '18:30']);   // restore defaults
  await expect(page.locator('#flash')).toContainText('saved');
});

test('an operator without a Security grant cannot read or change the settings', async ({ page }) => {
  await login(page, 'sec-op-ungranted', 'finished_goods');
  expect((await page.request.get('/api/security/attendance/settings')).status()).toBe(403);
  const put = await page.request.put('/api/security/attendance/settings', { data: { day_start: '05:00', day_late: '08:15', night_start: '17:30', night_late: '18:30' } });
  expect(put.status()).toBe(403);
});
