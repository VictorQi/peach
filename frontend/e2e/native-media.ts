/* 保存目录、查看并继续首扫、搜索播放都使用同一份隔离配置和账本。 */
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import type { Locator } from 'playwright-core';
import { CONFIGURATION_ROUTE, launch, requiredEnv, visit, VIEWPORTS } from './harness.ts';

const browser = await launch();
const artifacts = '../build/agent-verification/native-media';
await mkdir(artifacts, { recursive: true });
const action = process.argv[2];
const route = action === 'save' ? '/configuration' : action === 'resume' ? '/tasks' : '/?thumb=0';
const opened = await visit(browser, route, VIEWPORTS[0]);
const { page, problems } = opened;
try {
  if (action === 'save') {
    const form = page.getByRole('form', { name: '媒体库与目录', exact: true });
    await form.getByRole('textbox', { name: '媒体目录 3', exact: true }).waitFor();
    assert.equal(await form.locator('[data-folder-row]').count(), 3);
    await form.getByRole('button', { name: /添加文件夹$/ }).first().click();
    const path = form.getByRole('textbox', { name: '媒体目录 4', exact: true });
    await path.fill(requiredEnv('PEACH_E2E_IMPORT_ROOT'));
    await path.blur();
    await form.screenshot({ path: join(artifacts, 'fourth.png') });
    const saved = page.waitForResponse(r => CONFIGURATION_ROUTE.test(r.url()) && r.request().method() === 'POST');
    await form.getByRole('button', { name: '保存并扫描', exact: true }).click();
    const response = await saved;
    assert.equal(response.status(), 200, await response.text());
    assert.equal(response.request().postDataJSON().scan_now, true);
    assert.equal((await response.json()).saved, true);
  } else if (action === 'resume') {
    const run = requiredEnv('PEACH_E2E_SCAN_ID');
    const row = page.locator(`[data-task-key="library-processing"][data-run-id="${run}"]`);
    const resume = row.locator('[data-copy-key="tasks.control.action.resume"]');
    await resume.waitFor();
    await page.getByRole('button', { name: '隐藏任务提示', exact: true }).click();
    await row.screenshot({ path: join(artifacts, 'tasks.png') });
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === `/api/tasks/${run}/control`),
      resume.click(),
    ]);
    assert.equal(response.status(), 200, await response.text());
    assert.equal(response.request().postDataJSON().action, 'resume');
  } else {
    assert.ok(action === 'play' || action === 'seek');
    const query = page.locator('#q');
    await query.fill('fourthmovie');
    const found = page.waitForResponse(r => {
      const url = new URL(r.url());
      return url.pathname === '/api/items' && url.searchParams.get('q') === 'fourthmovie';
    });
    await query.press('Enter');
    assert.equal((await (await found).json()).items.length, 1);
    const card = page.locator('#grid [data-media-card]').filter({ hasText: /fourthmovie/i });
    await card.waitFor();
    await page.screenshot({ path: join(artifacts, 'search.png') });
    await card.locator('[data-media-title]').click();
    const video = page.locator('#stage video.vjs-tech');
    await video.waitFor({ state: 'attached' });
    await video.evaluate((node: HTMLVideoElement) => { node.muted = true });
    await page.locator('#stage media-play-button').click();
    await page.waitForFunction(() => {
      const player = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
      return player && player.videoWidth > 0 && player.currentTime > 0.15;
    });
    await page.screenshot({ path: join(artifacts, 'playing.png') });
    if (action === 'seek') await seekAndResume(card, video);
  }
  assert.deepEqual(problems, []);
} catch (error) {
  await page.screenshot({ path: join(artifacts, 'failure.png') });
  throw error;
} finally {
  await opened.close();
  await browser.close();
}

async function seekAndResume(card: Locator, video: Locator) {
  await page.locator('#stage media-play-button').click();
  await page.waitForFunction(() => document.querySelector<HTMLVideoElement>('#stage video.vjs-tech')?.paused);
  const info = await video.evaluate((node: HTMLVideoElement & { webkitAudioDecodedByteCount: number }) => ({
    duration: node.duration, audio: node.webkitAudioDecodedByteCount,
  }));
  assert.equal(info.duration, 12);
  assert.ok(info.audio > 0, '样片没有解码出音轨');
  const progress = await page.locator('#stage .vjs-progress-control').boundingBox();
  assert.ok(progress);
  const saved = page.waitForResponse(response => {
    if (new URL(response.url()).pathname !== '/api/player/memory' || response.request().method() !== 'PUT') return false;
    return Math.abs((response.request().postDataJSON().position?.seconds ?? 0) - 6) < 0.5;
  });
  const y = progress.y + 3;
  await page.mouse.move(progress.x + progress.width * 0.15, y);
  await page.mouse.down();
  await page.mouse.move(progress.x + progress.width * 0.5, y, { steps: 6 });
  await page.mouse.up();
  const memory = await saved;
  assert.ok(memory.ok());
  const seconds = memory.request().postDataJSON().position.seconds;
  await atPosition(seconds);

  const fullscreen = page.locator('#stage media-fullscreen-button');
  await fullscreen.click();
  await page.waitForFunction(() => !!document.fullscreenElement);
  await page.screenshot({ path: join(artifacts, 'fullscreen.png') });
  await fullscreen.click();
  await page.waitForFunction(() => !document.fullscreenElement);
  const menu = page.locator('#stage [data-player-quality]>button');
  await menu.click();
  await page.locator('#stage [data-player-subtitles]').click();
  for (const [language, line] of [['英语', 'Peach sample'], ['简体中文', '本地示例']] as const) {
    await page.locator('[data-subtitle-track]').filter({ hasText: language }).click();
    await page.locator('.vjs-peach-captions').filter({ hasText: line }).waitFor();
  }
  await page.screenshot({ path: join(artifacts, 'subtitles.png') });
  await menu.click();
  await closePlayback();
  await card.locator('[data-media-title]').click();
  await atPosition(seconds);
  await page.screenshot({ path: join(artifacts, 'reopened.png') });
  const src = new URL(await video.evaluate((node: HTMLVideoElement) => node.currentSrc));
  assert.equal(src.pathname, '/stream');
  const request = { headers: { Range: 'bytes=3-19' } };
  const head = await page.request.head(src.toString(), request);
  assert.equal(head.status(), 206);
  assert.equal(head.headers()['content-length'], '17');
  const part = await page.request.get(src.toString(), request);
  assert.equal(part.status(), 206);
  assert.equal((await part.body()).length, 17);
  const outside = await page.request.get(src.toString(), { headers: { Range: 'bytes=999999999999-' } });
  assert.equal(outside.status(), 416);
  await closePlayback();
}

async function atPosition(seconds: number) {
  await page.waitForFunction(expected => {
    const player = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return player && !player.seeking && player.readyState >= 2 && Math.abs(player.currentTime - expected) < 0.1;
  }, seconds);
}

async function closePlayback() {
  const cancelled = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/stream-cancel' && response.request().method() === 'POST');
  await page.locator('#closeStage').click();
  await page.locator('#stage[open]').waitFor({ state: 'detached' });
  assert.equal((await cancelled).status(), 200);
}
