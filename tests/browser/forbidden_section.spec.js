/*
 * Regression suite for the raw `{"error":"forbidden_section"}` screen.
 *
 * Root cause: static/sales.js rendered several "export" links as plain
 * <a href="/api/sales/reports/..."> anchors. A successful response carries
 * a Content-Disposition header that makes the browser download the file
 * without navigating away, but an ERROR response (403 forbidden_section,
 * or any other) has no such header, so a plain top-level click lands the
 * whole browser on that raw JSON. Separately, webapp/routes/pages.py's
 * first_authorized_page() picked a landing page purely from the user's
 * ROLE, ignoring which section their session was actually logged into,
 * which could send a user through an extra hop via a page whose OWN
 * section guard then bounced them again.
 *
 * These tests prove: an unauthorized PAGE navigation always lands on a
 * real authorized HTML page (never raw JSON, never more than a couple of
 * hops), while an unauthorized API call still correctly returns 403 JSON.
 */
const { test, expect } = require('@playwright/test');

async function apiLogin(page, username, password, section) {
  const res = await page.request.post('/api/login', { data: { username, password, section } });
  expect(res.ok(), await res.text()).toBeTruthy();
  return res;
}

async function countNavigations(page, action) {
  let count = 0;
  const onNav = () => { count += 1; };
  page.on('framenavigated', onNav);
  await action();
  await page.waitForLoadState('networkidle').catch(() => {});
  // Some bounces land on a server-side redirect straight to the final
  // page; others land on "/" first, which then does its OWN client-side
  // `location.href=` once its boot JS reads the session (e.g.
  // dashboard.html -> "/" -> /sales.html). "/" is never a final authorized
  // landing page for an already-authenticated user, so if we're still
  // sitting on it, wait for that second hop rather than racing it.
  if (new URL(page.url()).pathname === '/') {
    await page.waitForURL((url) => url.pathname !== '/', { timeout: 5000 }).catch(() => {});
    await page.waitForLoadState('networkidle').catch(() => {});
  }
  page.off('framenavigated', onNav);
  return count;
}

test.describe('Sales Person', () => {
  test('A: direct unauthorized PAGE URL redirects to /sales.html, never raw JSON', async ({ page }) => {
    await apiLogin(page, 'fs-salesperson', 'BrowserPass123', 'sales');
    const navCount = await countNavigations(page, () => page.goto('/admin.html'));
    expect(navCount).toBeLessThanOrEqual(3);
    expect(page.url()).toMatch(/\/sales\.html$/);

    const bodyText = (await page.textContent('body')) || '';
    expect(bodyText).not.toContain('forbidden_section');
    await expect(page.getByRole('heading', { name: 'Daily accountability' })).toBeVisible();
  });

  test('A2: direct unauthorized Finished Goods page also lands on /sales.html', async ({ page }) => {
    await apiLogin(page, 'fs-salesperson', 'BrowserPass123', 'sales');
    const navCount = await countNavigations(page, () => page.goto('/dashboard.html'));
    expect(navCount).toBeLessThanOrEqual(3);
    expect(page.url()).toMatch(/\/sales\.html$/);
    const bodyText = (await page.textContent('body')) || '';
    expect(bodyText).not.toContain('forbidden_section');
  });

  test('B: unauthorized API call still returns 403 JSON forbidden_section', async ({ page }) => {
    await apiLogin(page, 'fs-salesperson', 'BrowserPass123', 'sales');
    const res = await page.request.get('/api/dashboard');
    expect(res.status()).toBe(403);
    expect((await res.json()).error).toBe('forbidden_section');
  });

  test('C: login lands on /sales.html', async ({ page }) => {
    await page.goto('/');
    await page.locator('[data-section="sales"]').click();
    await page.locator('#usernameInput').fill('fs-salesperson');
    await page.locator('#passwordInput').fill('BrowserPass123');
    await page.locator('#loginBtn').click();
    await expect(page).toHaveURL(/\/sales\.html/);
    await expect(page.getByRole('heading', { name: 'Daily accountability' })).toBeVisible();
  });

  test('D: refreshing /sales.html returns a normal 200 page', async ({ page }) => {
    await apiLogin(page, 'fs-salesperson', 'BrowserPass123', 'sales');
    const res = await page.goto('/sales.html');
    expect(res.status()).toBe(200);
    await page.reload();
    await expect(page.getByRole('heading', { name: 'Daily accountability' })).toBeVisible();
    const bodyText = (await page.textContent('body')) || '';
    expect(bodyText).not.toContain('forbidden_section');
  });

  test('G: no redirect loop visiting several unauthorized pages in a row', async ({ page }) => {
    await apiLogin(page, 'fs-salesperson', 'BrowserPass123', 'sales');
    for (const target of ['/admin.html', '/dashboard.html', '/spare-parts.html', '/requests.html']) {
      const navCount = await countNavigations(page, () => page.goto(target));
      expect(navCount, `navigating to ${target}`).toBeLessThanOrEqual(3);
      expect(page.url()).toMatch(/\/sales\.html$/);
    }
  });
});

test.describe('ordinary role with one explicit section grant', () => {
  test('E: lands on the authorized Finished Goods page', async ({ page }) => {
    await apiLogin(page, 'fs-fg-manager', 'BrowserPass123', 'finished_goods');
    const res = await page.goto('/dashboard.html');
    expect(res.status()).toBe(200);
    const bodyText = (await page.textContent('body')) || '';
    expect(bodyText).not.toContain('forbidden_section');
  });

  test('unauthorized Sales page for this user redirects, never raw JSON', async ({ page }) => {
    await apiLogin(page, 'fs-fg-manager', 'BrowserPass123', 'finished_goods');
    const navCount = await countNavigations(page, () => page.goto('/sales.html'));
    expect(navCount).toBeLessThanOrEqual(3);
    expect(page.url()).not.toMatch(/\/sales\.html$/);
    const bodyText = (await page.textContent('body')) || '';
    expect(bodyText).not.toContain('forbidden_section');
  });
});

test.describe('Super Admin', () => {
  test('F: existing global navigation unchanged', async ({ page }) => {
    const username = process.env.SUPERADMIN_USERNAME || 'admin';
    const password = process.env.SUPERADMIN_PASSWORD || 'admin12345';
    await apiLogin(page, username, password, 'finished_goods');
    for (const target of ['/admin.html', '/dashboard.html', '/sales.html', '/spare-parts.html']) {
      const res = await page.goto(target);
      expect(res.status(), target).toBe(200);
    }
  });
});

test.describe('mobile and desktop', () => {
  for (const viewport of [{ width: 375, height: 812, label: 'H: mobile' }, { width: 1280, height: 900, label: 'I: desktop' }]) {
    test(`${viewport.label} - unauthorized page navigation never shows raw JSON`, async ({ page }) => {
      await page.setViewportSize(viewport);
      await apiLogin(page, 'fs-salesperson', 'BrowserPass123', 'sales');
      const navCount = await countNavigations(page, () => page.goto('/admin.html'));
      expect(navCount).toBeLessThanOrEqual(3);
      expect(page.url()).toMatch(/\/sales\.html$/);
      const bodyText = (await page.textContent('body')) || '';
      expect(bodyText).not.toContain('forbidden_section');
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      expect(overflow).toBeLessThanOrEqual(0);
    });
  }
});

test.describe('report/export links never navigate the page', () => {
  test('clicking a Reconciliation export link does not leave the Sales page', async ({ page }) => {
    await page.goto('/');
    await page.locator('[data-section="sales"]').click();
    await page.locator('#usernameInput').fill('fs-salesperson');
    await page.locator('#passwordInput').fill('BrowserPass123');
    await page.locator('#loginBtn').click();
    await expect(page).toHaveURL(/\/sales\.html/);

    await page.locator('[data-view="history"]').click();
    const from = new Date(); from.setDate(from.getDate() - 7);
    const to = new Date();
    await page.locator('#historyFrom').fill(from.toISOString().slice(0, 10));
    await page.locator('#historyTo').fill(to.toISOString().slice(0, 10));
    await page.locator('#loadHistory').click();

    const link = page.locator('[data-report-url]').first();
    await expect(link).toBeVisible();
    await link.click();
    // Still on the Sales page - a real download, never a top-level
    // navigation to the raw API URL the link points at.
    await expect(page).toHaveURL(/\/sales\.html/);
    await expect(page.getByRole('heading', { name: 'Daily accountability' })).toBeVisible();
  });
});
