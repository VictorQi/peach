import type { Page } from 'playwright-core';
import type { FeedNewItem } from '../src/react/feed-new/feed-new.ts';

export const performerPath = '/performers/90101';

/** 资料页保留新作行。路由、取数、封面与卡片操作都由应用处理。 */
export async function preparePerformer(page: Page): Promise<void> {
  // 隔离演示库没有这个人物，用应用自己的入口承载深链。
  await page.route(url => url.pathname === performerPath, async route => {
    const response = await route.fetch({ url: new URL('/', route.request().url()).href });
    await route.fulfill({ response });
  });
  await page.route(url => url.pathname === '/api/entity', route => route.fulfill({ json: {
    id: 90101, kind: 'performer', canonical_name: '示例人物', aliases: [], display_aliases: [], user_aliases: [],
    asset_count: 12, tags: [], related_performers: [], links: [], metadata: {}, has_image: false,
    has_avatar: false, avatar_focus: null, representative_asset_id: null, entry_links: [], feed: null,
  } }));
  const videos = Array.from({ length: 12 }, (_, i) => ({
    id: 91000 + i, name: '资料页作品 ' + i, medium: 'video', duration: 90, has_thumb: false,
  }));
  await page.route(url => url.pathname === '/api/items', route => {
    const start = Number(new URL(route.request().url()).searchParams.get('offset') || 0);
    return route.fulfill({ json: { items: videos.slice(start), total: videos.length, has_more: false } });
  });
  await page.route(url => url.pathname === '/api/photos', route => route.fulfill({ json: {
    kind: 'performer', name: '示例人物', entity_id: 90101, total: 0, sample_total: 0, sets: [], items: [], has_more: false,
  } }));
}

export async function stubPerformerDiscoveries<Item extends FeedNewItem>(page: Page, items: readonly Item[]): Promise<void> {
  await preparePerformer(page);
  await page.route(url => url.pathname === '/api/feeds/discoveries' && url.searchParams.get('entity') === '90101', route =>
    route.fulfill({ json: { ok: true, items } }));
}
