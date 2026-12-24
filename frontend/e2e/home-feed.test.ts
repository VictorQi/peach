import { performerPath, preparePerformer } from './home-discoveries-fixture.ts';
import assert from 'node:assert/strict';
import { after, before, describe, it } from 'node:test';

import type { Browser, Page } from 'playwright-core';

import { expectBody, launch, settle, visit, VIEWPORTS, type Visit } from './harness.ts';
import { openPanel, stubServer, type Server } from './settings-fixture.ts';
import { prepareKnownHomeFeed } from './home-feed-fixture.ts';

const DESKTOP = VIEWPORTS.find((viewport) => !viewport.mobile)!;

const item = (id: number) => ({
  id, code: `EXM-${String(id).padStart(3, '0')}`, title: `示例新作 ${id}`, link: null, cover_url: null,
  has_cover: false, cover_frame: null, poster_box: null, release_date: '2026-09-30',
  studio: null, performers: null, read: false, ignored: false, scrape_error: null,
});

interface Feed { reads: string[]; writes: Record<string, unknown>[]; items: number[] }

// 在资料页第一次取数之前装好读写桩。
async function openPerformer(browser: Browser): Promise<Visit & { feed: Feed; server: Server }> {
  const opened = await visit(browser, '/stats', DESKTOP, preparePerformer);
  const { page } = opened;
  const feed: Feed = { reads: [], writes: [], items: [1, 2] };
  await page.route(/\/api\/feeds\/discoveries\?/, (route) => {
    feed.reads.push(new URL(route.request().url()).search);
    return route.fulfill({ json: { ok: true, more: false, items: feed.items.map(item) } });
  });
  await page.route((url) => url.pathname === '/api/feeds/discovery', (route) => {
    feed.writes.push(JSON.parse(route.request().postData() || '{}'));
    return route.fulfill({ json: { ok: true } });
  });
  const server = await stubServer(page);
  await page.goto(new URL(performerPath, page.url()).href, { waitUntil: 'load' });
  await expectBody(page, performerPath, [page.locator('[data-feed-new] [data-feed-id="2"]')]);
  await settle(page);
  return { ...opened, feed, server };
}

/** 卡上那两颗键藏在悬停工具里：先移上去再点。 */
async function press(page: Page, id: number, action: string): Promise<void> {
  const card = page.locator(`[data-feed-new] [data-feed-id="${id}"]`);
  await card.hover();
  await card.locator(`[data-feed-action="${action}"]`).click();
}

async function until(page: Page, condition: () => boolean, message: string): Promise<void> {
  for (let tries = 0; tries < 100 && !condition(); tries += 1) await page.waitForTimeout(50);
  assert.ok(condition(), message);
}

describe('首页与人物页的新作范围', () => {
  let browser: Browser;
  before(async () => { browser = await launch() });
  after(async () => { await browser?.close() });

  for (const viewport of VIEWPORTS) it(`${viewport.name}：即使上次有新作，首页也直接显示馆藏且不请求新作`, async () => {
    let reads = 0;
    const opened = await visit(browser, '/', viewport, async page => {
      await prepareKnownHomeFeed(page);
      await page.route('**/api/feeds/discoveries?*', route => {
        reads++;
        return route.fulfill({ json: { ok: true, items: [], more: false } });
      });
    });
    try {
      await opened.page.locator('#grid [data-media-card]').first().waitFor();
      await settle(opened.page);
      assert.equal(reads, 0);
      assert.equal(await opened.page.locator('#feedNew').count(), 0);
      assert.deepEqual(opened.problems, []);
    } finally { await opened.close(); }
  });

  it('标为已看过留在原位变淡，不想看当场消失，收完整块藏起；请求体只带这一条', { timeout: 60_000 }, async () => {
    const opened = await openPerformer(browser);
    const { page, feed } = opened;
    try {
      assert.ok(feed.reads.length >= 1, '资料页没有取数');
      for (const search of feed.reads) {
        assert.deepEqual(Object.fromEntries(new URLSearchParams(search)), { limit: '12', entity: '90101' });
      }
      await press(page, 2, 'read');
      await page.locator('[data-feed-new] [data-feed-id="2"].isread').waitFor({ timeout: 5_000 });
      await press(page, 1, 'ignore');
      await page.locator('[data-feed-new] [data-feed-id="1"]').waitFor({ state: 'detached', timeout: 5_000 });
      assert.equal(await page.locator('[data-feed-new]').isHidden(), false, '还剩一张就不该藏起');
      assert.deepEqual(feed.writes, [{ action: 'read', ids: [2] }, { action: 'ignore', ids: [1] }]);
      await press(page, 2, 'ignore');
      await page.locator('[data-feed-new]').waitFor({ state: 'hidden', timeout: 5_000 });
      assert.equal(await page.locator('[data-feed-new] [data-feed-id]').count(), 0);
      assert.deepEqual(opened.problems, []);
    } finally {
      await opened.close();
    }
  });

  it('人物页已显示新作时切换合集设置，只刷新一次并替换旧卡片', { timeout: 60000 }, async () => {
    const opened = await openPerformer(browser);
    const { page, feed, server } = opened;
    try {
      const booted = feed.reads.length;
      feed.items = [4];
      await openPanel(page, 'JAV 与新作');
      const toggle = page.locator('#feedHideGroupSetting');
      const was = await toggle.isChecked();
      await page.locator('label[data-setting-row]').filter({ has: toggle }).click();
      await until(page, () => server.posts.some((post) => post.path === '/api/settings'
        && post.body.feedHideGroupCompilations === !was), '合集开关没有写回服务端');
      await until(page, () => feed.reads.length === booted + 1,
        `改了合集开关应重取一次，实际 ${feed.reads.length - booted} 次`);
      await page.locator('[data-feed-new] [data-feed-id="4"]').waitFor({ state: 'attached', timeout: 5_000 });
      assert.equal(await page.locator('[data-feed-new] [data-feed-id]').count(), 1);
      assert.deepEqual(opened.problems, []);
    } finally {
      await opened.close();
    }
  });

  it('封面格说清在等什么；「优先处理」只当场取这一部、不跳详情，没取到换成这一次的原因；没认出的头像也能悬停抬起', { timeout: 60_000 }, async () => {
    const opened = await openPerformer(browser);
    const { page } = opened;
    const covers: unknown[] = [];
    try {
      // 后挂的桩先接：把这一行换成两档状态，再重载从第一趟取数起接住。
      await page.route(/\/api\/feeds\/discoveries\?/, (route) => route.fulfill({ json: { ok: true, more: false, items: [
        { ...item(1), cover_state: 'queued', cover_reason: '排在新作资料采集后面，资料取完就取封面', performers: '未登记、已登记',
          performer_refs: [{ id: null, name: '未登记', has_image: false }, { id: 42, name: '已登记', has_image: false }] },
        { ...item(2), cover_state: 'missing', cover_reason: '上次没取到：官方图片主机都连不上' }] } }));
      await page.route((url) => url.pathname === '/api/jav/cover', (route) => {
        covers.push(JSON.parse(route.request().postData() || '{}'));
        return route.fulfill({ json: { ok: true, has_cover: false, cover_version: '', message: '官方封面地址都没有取到图片' } });
      });
      await page.reload({ waitUntil: 'load' });
      const first = page.locator('[data-feed-new] [data-feed-id="1"]');
      await first.locator('[data-feed-cover-state="queued"]').waitFor({ timeout: 5_000 });
      await settle(page);
      assert.equal(await page.locator('[data-feed-new] [data-feed-id="2"] [data-feed-cover-state="missing"] .feedcoverreason').textContent(),
        '上次没取到：官方图片主机都连不上');
      const unknown = first.locator('.mavstack span.mav');
      await unknown.hover();
      assert.equal(await unknown.evaluate((node) => node.matches(':hover')), true, '没认出的头像接不住指针，叠放头像抬不起来');
      await first.locator('[data-feed-action="prioritise"]').click();
      await first.locator('[data-feed-cover-state="missing"]').waitFor({ timeout: 5_000 });
      assert.equal(await first.locator('.feedcoverreason').textContent(), '官方封面地址都没有取到图片');
      assert.equal(await first.locator('[data-feed-action="prioritise"]').textContent(), '立即重试');
      assert.deepEqual(covers, [{ code: 'EXM-001' }]);
      assert.equal(new URL(page.url()).pathname, performerPath, '按键不该跟着跳进详情');
      assert.deepEqual(opened.problems, []);
    } finally {
      await opened.close();
    }
  });
});
