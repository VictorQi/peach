import assert from 'node:assert/strict';
import { after, before, describe, it } from 'node:test';
import type { Browser } from 'playwright-core';
import { launch, settle, VIEWPORTS, visit } from './harness.ts';

describe('馆藏长列表', () => {
  let browser: Browser;
  before(async () => { browser = await launch(); });
  after(async () => { await browser?.close(); });

  it('长列表随机滚动与跨断点缩放后仍能定位作品', { timeout: 150_000 }, async t => {
    const videos = Array.from({ length: 100 }, (_, i) => ({
      id: 99300 + i, name: '馆藏 ' + i, medium: 'video', duration: 90, has_thumb: false,
    }));
    const opened = await visit(browser, '/', VIEWPORTS[0]!, async page => {
      await page.addInitScript(() => localStorage.setItem('peach.catalog-view.v1', 'list'));
      await page.route('**/api/items?*', route => {
        const params = new URL(route.request().url()).searchParams;
        const limit = Number(params.get('limit')) || 20;
        const offset = Number(params.get('offset') || 0);
        return route.fulfill({ json: {
          items: videos.slice(offset, offset + limit), total: videos.length, has_more: offset + limit < videos.length,
        } });
      });
    });
    const { page } = opened;
    try {
      const size = page.getByRole('button', { name: /每页显示数量/ });
      await page.locator('[data-catalog-row]').first().waitFor({ timeout: 12000 });
      await size.scrollIntoViewIfNeeded();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      await size.click({ timeout: 10000 });
      await page.getByRole('option', { name: '每页 100 部', exact: true }).click();
      await page.locator('[data-catalog-row][data-id="99399"]').waitFor({ state: 'attached' });
      await settle(page);
      const session = await page.context().newCDPSession(page);
      await session.send('Performance.enable');
      const metrics = async () => Object.fromEntries((await session.send('Performance.getMetrics')).metrics.map(m => [m.name, m.value]));
      for (const width of [1440, 759, 760, 761, 390]) {
        await page.setViewportSize({ width, height: 844 });
        const start = await metrics();
        const result = await page.evaluate(async () => {
          const rows = Array.from(document.querySelectorAll<HTMLElement>('[data-catalog-row]'));
          const frame = () => new Promise<number>(resolve => requestAnimationFrame(resolve));
          let seed = 650;
          const frames = [];
          for (let i = 0; i < 10; i++) {
            seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
            const row = rows[i === 0 ? 99 : i === 1 ? 0 : seed % rows.length]!;
            row.scrollIntoView({ block: 'center', behavior: 'instant' });
            await frame();
            const rect = row.getBoundingClientRect();
            if (rect.bottom <= 0 || rect.top >= innerHeight || rect.height <= 0) throw Error('定位失败 ' + row.dataset.id);
          }
          window.scrollTo(0, 0);
          let previous = await frame();
          for (let i = 1; i <= 30; i++) {
            window.scrollBy(0, 55);
            const now = await frame();
            frames.push(now - previous);
            previous = now;
          }
          frames.sort((a, b) => a - b);
          return { rows: rows.length, p95: frames[28], slow: frames.filter(ms => ms > 33.4).length, y: scrollY };
        });
        const end = await metrics();
        t.diagnostic(JSON.stringify({ width, ...result, layoutMs: Math.round(1000 * (end.LayoutDuration - start.LayoutDuration)), styleMs: Math.round(1000 * (end.RecalcStyleDuration - start.RecalcStyleDuration)) }));
        assert.equal(result.rows, 100);
        assert.ok(result.y > 0);
      }
      assert.deepEqual(opened.problems, []);
    } finally { await opened.close(); }
  });
});
