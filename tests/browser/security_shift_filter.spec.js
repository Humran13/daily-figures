/*
 * Security -> Attendance Reports: Shift filter and row sorting. Run against a
 * server seeded by scripts/_security_browser_seed.py (fresh scratch DB), at
 * 375x812 (default) and 1280x900. Uses default Attendance Settings.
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

const ROWS = [
  [32, '2026-10-05 07:45:00', 0], [32, '2026-10-05 17:00:00', 1],
  [32, '2026-10-12 18:05:00', 0], [32, '2026-10-13 04:58:00', 1],
  [32, '2026-10-14 07:45:00', 0], [32, '2026-10-14 15:00:00', 1],
  [32, '2026-10-14 18:40:00', 0], [32, '2026-10-15 04:00:00', 1],
  [32, '2026-10-31 18:00:00', 0], [32, '2026-11-01 04:55:00', 1],
  [33, '2026-10-06 08:30:00', 0], [33, '2026-10-06 16:00:00', 1],
  [35, '2026-10-20 18:10:00', 0], [35, '2026-10-21 04:30:00', 1],
];
async function preview(page) {
  await Promise.all([page.waitForResponse((r) => r.url().includes('/api/security/attendance/report?') && r.ok()), page.click('#previewBtn')]);
}
const norm = async (loc) => (await loc.innerText()).replace(/\s+/g, ' ');

test('Shift filter and sorting: screen, combinations, exports, layout', async ({ page }) => {
  await login(page, 'sec-mgr', 'security');
  await page.goto('/security.html#import');
  await page.setInputFiles('#userFile', { name: 'user.dat', mimeType: 'application/octet-stream', buffer: userDat([[32, 'Filter Tester'], [33, 'Other Person'], [34, 'Empty Person'], [35, 'Night Only']]) });
  await page.setInputFiles('#attFiles', [{ name: 'CKO_attlog.dat', mimeType: 'application/octet-stream', buffer: attlog(ROWS) }]);
  await page.click('#analyseBtn');
  await expect(page.locator('#importBtn')).toBeEnabled();
  await page.click('#importBtn');
  await expect(page.locator('#flash')).toContainText('Imported');

  await page.goto('/security.html#reports');
  await page.selectOption('#monthSelect', '2026-10');
  // Controls: visible, defaults, no overlap or overflow.
  await expect(page.locator('#shiftSelect')).toBeVisible();
  await expect(page.locator('#shiftSelect')).toHaveValue('all');
  await expect(page.locator('#shiftSelect option')).toHaveText(['All Shifts', 'Day Shift', 'Night Shift']);
  await expect(page.locator('#sortSelect')).toBeVisible();
  await noOverflow(page);
  await noOverlap(page, ['#monthSelect', '#empSearch', '#empSelect', '#shiftSelect', '#sortSelect', '#previewBtn', '#everyoneBtn']);

  // All Employees follows the filter (server totals, relabelled "without" column).
  await page.fill('#empSearch', 'Filter Tester');
  await expect(page.locator('#overview tbody tr')).toHaveCount(1);
  await expect(page.locator('#overview thead')).toContainText('Days without records');
  const allRow = await norm(page.locator('#overview tbody tr'));
  await page.selectOption('#shiftSelect', 'night');
  await expect(page.locator('#overview thead')).toContainText('Days without Night Shift records');
  await expect(page.locator('#overviewTitle')).toContainText('Night Shift');
  const nightRow = await norm(page.locator('#overview tbody tr'));
  expect(nightRow).not.toBe(allRow);
  await page.selectOption('#shiftSelect', 'day');
  await expect(page.locator('#overview thead')).toContainText('Days without Day Shift records');
  // Inclusion filter: employees with zero records of the selected shift are omitted entirely.
  await page.fill('#empSearch', '');
  const names = async () => (await page.locator('#overview tbody tr').allInnerTexts()).map((s) => s.replace(/\s+/g, ' '));
  const listed = async () => { const n = await names(); return ['Filter Tester', 'Other Person', 'Empty Person', 'Night Only'].filter((x) => n.some((r) => r.includes(x))); };
  await page.selectOption('#shiftSelect', 'all');
  await expect.poll(listed).toEqual(['Filter Tester', 'Other Person', 'Empty Person', 'Night Only']);
  await page.selectOption('#shiftSelect', 'day');
  await expect.poll(listed).toEqual(['Filter Tester', 'Other Person']);
  await page.selectOption('#shiftSelect', 'night');
  await expect.poll(listed).toEqual(['Filter Tester', 'Night Only']);
  for (const shift of ['day', 'night']) {
    await page.selectOption('#shiftSelect', shift);
    await expect.poll(async () => (await page.locator('#overview tbody tr').count()) > 0).toBeTruthy();
    for (const cell of await page.locator('#overview tbody tr td[data-label="Days with records"]').allInnerTexts()) expect(Number(cell)).toBeGreaterThan(0);
  }
  // Search + shift: a Day-only employee has no Night records, so nothing is listed.
  await page.selectOption('#shiftSelect', 'night');
  await page.fill('#empSearch', 'Other Person');
  await expect(page.locator('#overview tbody')).toContainText('No employees match.');
  await page.fill('#empSearch', 'Night Only');
  await expect(page.locator('#overview tbody')).toContainText('Night Only');
  // Sorting never brings excluded employees back.
  await page.fill('#empSearch', '');
  await page.selectOption('#sortSelect', 'day_first');
  await page.click('#everyoneBtn');
  await expect(page.locator('.sr')).toHaveCount(2);
  await expect(page.locator('.sr .name')).toHaveText(['Filter Tester', 'Night Only']);
  await page.selectOption('#sortSelect', 'date_asc');
  await page.selectOption('#shiftSelect', 'day');
  await page.click('#everyoneBtn');
  await expect(page.locator('.sr')).toHaveCount(2);
  await expect(page.locator('.sr .name')).toHaveText(['Filter Tester', 'Other Person']);
  await page.selectOption('#shiftSelect', 'night');
  await page.fill('#empSearch', 'Filter Tester');
  await noOverflow(page);

  // Individual report: Night only, cross-midnight intact.
  await page.selectOption('#shiftSelect', 'night');
  await page.locator('#overview [data-view]').first().click();
  await expect(page.locator('.sr')).toHaveCount(1);
  await expect(page.locator('.sr .kicker')).toContainText('NIGHT SHIFT');
  await expect(page.locator('.sr .meta')).toContainText('Shift: Night Shift');
  await expect(page.locator('.sr .rules')).toContainText('Night Shift: 17:30-05:00 next day, late after 18:30');
  let text = await norm(page.locator('.sr tbody'));
  expect(text).toMatch(/31 Oct 2026 Sat Night 18:00:00 01 Nov 04:55:00 On time/);
  expect(text).toMatch(/12 Oct 2026 Mon Night 18:05:00 13 Oct 04:58:00 On time/);
  expect(text).toMatch(/14 Oct 2026 Wed Night 18:40:00 15 Oct 04:00:00 Late/);
  expect(text).not.toMatch(/\bDay 0\d:|No record/);
  await expect(page.locator('.sr tbody tr')).toHaveCount(3);
  await expect(page.locator('.sr .sum')).toContainText('Days without Night Shift records');
  await noOverflow(page);

  // Day only.
  await page.selectOption('#shiftSelect', 'day');
  await preview(page);
  await expect(page.locator('.sr .kicker')).toContainText('DAY SHIFT');
  await expect(page.locator('.sr tbody tr')).toHaveCount(2);
  text = await norm(page.locator('.sr tbody'));
  expect(text).toMatch(/05 Oct 2026 Mon Day 07:45:00 17:00:00 On time/);
  expect(text).not.toContain('Night');

  // Sorting + filter: All Shifts, Night first / Day first / newest first.
  await page.selectOption('#shiftSelect', 'all');
  await page.selectOption('#sortSelect', 'night_first');
  await preview(page);
  const shiftsCol = async () => (await page.locator('.sr tbody td.shift').allInnerTexts()).filter((s) => s !== '-');
  let shifts = await shiftsCol();
  expect(shifts.slice(0, 4)).toEqual(['Night', 'Night', 'Night', 'Day']);
  await page.selectOption('#sortSelect', 'day_first');
  await preview(page);
  shifts = await shiftsCol();
  expect(shifts.slice(0, 3)).toEqual(['Day', 'Day', 'Night']);
  await page.selectOption('#sortSelect', 'date_desc');
  await preview(page);
  const firstDate = (await page.locator('.sr tbody tr').first().innerText()).replace(/\s+/g, ' ');
  expect(firstDate).toMatch(/^31 Oct 2026/);
  await page.selectOption('#sortSelect', 'date_asc');
  await page.selectOption('#shiftSelect', 'night');
  await page.selectOption('#sortSelect', 'date_desc');
  await preview(page);
  await expect(page.locator('.sr tbody tr').first()).toContainText('31 Oct 2026');
  await expect(page.locator('.sr tbody tr')).toHaveCount(3);

  // Exports carry the preview's filter, even if the dropdown changes afterwards.
  await page.selectOption('#shiftSelect', 'day');
  const reqs = [];
  page.on('request', (r) => { if (r.url().includes('/report.')) reqs.push(r.url()); });
  for (const [id, ext] of [['#exPdf', 'pdf'], ['#exXlsx', 'xlsx'], ['#exDocx', 'docx']]) {
    const [dl] = await Promise.all([page.waitForEvent('download'), page.click(id)]);
    expect(dl.suggestedFilename()).toMatch(new RegExp('\\.' + ext + '$'));
  }
  expect(reqs.length).toBe(3);
  for (const u of reqs) { expect(u).toContain('shift=night'); expect(u).toContain('sort=date_desc'); }
  for (const id of ['#exPdf', '#exXlsx', '#exDocx', '#printBtn']) await expect(page.locator(id)).toBeVisible();
  await noOverlap(page, ['#exPdf', '#exXlsx', '#exDocx', '#printBtn']);

  // Everyone with a filter, then reset to All Shifts restores today's behaviour.
  await page.selectOption('#shiftSelect', 'all');
  await page.selectOption('#sortSelect', 'date_asc');
  await page.click('#everyoneBtn');
  await expect(page.locator('.sr').first()).toBeVisible();
  await expect(page.locator('.sr .kicker').first()).toHaveText('BIOMETRIC ATTENDANCE REPORT');
  await expect(page.locator('.sr .meta').first()).not.toContainText('Shift:');
  await noOverflow(page);
});
