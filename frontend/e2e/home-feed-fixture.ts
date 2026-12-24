import type { Page } from 'playwright-core';

/** 模拟旧版本写入非空缓存、服务器仍返回首页有新作的情况。 */
export async function prepareKnownHomeFeed(page: Page): Promise<void> {
  await page.addInitScript(() => localStorage.setItem('peach.home-feed.v1', '1'));
  await page.route('**/api/entity/shapes', async route => {
    const response = await route.fetch();
    const data = await response.json();
    await route.fulfill({ response, json: { ...data, home: { ...data.home, feed: true } } });
  });
}
