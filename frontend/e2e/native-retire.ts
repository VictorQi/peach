import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { launch, requiredEnv } from './harness.ts';

const browser = await launch();
const origin = requiredEnv('PEACH_E2E_ORIGIN');
const step = requiredEnv('PEACH_E2E_STEP');
const page = await browser.newPage({ locale: 'zh-CN', viewport: { width: 1280, height: 800 } });
const artifacts = '../build/agent-verification/retire';
await mkdir(artifacts, { recursive: true });
page.setDefaultTimeout(7000);
const errors: string[] = [];
page.on('pageerror', error => { errors.push(error.message); console.error(error.message); });
page.on('request', request => {
  if (!request.url().endsWith('/api/diagnostics/client-error')) return;
  const { kind } = request.postDataJSON();
  if (!['context', 'performance'].includes(kind)) errors.push('client diagnostic ' + kind);
});
page.on('response', response => {
  const { pathname, search } = new URL(response.url());
  if (response.status() >= 400 || pathname.startsWith('/api/')) console.info(response.status(), pathname, search);
  if (response.status() >= 400) errors.push(response.status() + ' ' + pathname);
});
await page.route('**/*', route => new URL(route.request().url()).origin === origin ? route.continue() : route.abort());
async function playback() {
  await page.goto(origin + '/');
  if (step === 'setup') {
    await page.waitForURL(origin + '/setup');
    await page.getByRole('button', { name: '输入路径' }).click();
    await page.getByPlaceholder('输入完整路径').fill(requiredEnv('PEACH_E2E_IMPORT_ROOT'));
    await page.getByRole('button', { name: '添加并开始' }).click();
    await page.waitForURL(origin + '/');
  }
  const cards = page.locator('#grid [data-media-card]');
  const target = cards.filter({hasText: /Peach Journey/});
  const extra = cards.filter({hasText: /Autumn/});
  await target.waitFor();
  await extra.waitFor();
  const search = page.locator('#q');
  await search.fill('Journey');
  await search.press('Enter');
  await extra.waitFor({state: 'hidden'});
  await target.waitFor();
  assert.equal(await cards.count(), 1);
  await target.click();
  await page.waitForFunction(() => Array.from(document.querySelectorAll('video')).some(v => v.currentTime > 0 && v.videoWidth === 480 && !v.seeking));
  const video = page.locator('video').first();
  if (step === 'resume') {
    const position = await video.evaluate(v => v.currentTime);
    console.info('Resumed from', position);
    assert.ok(position >= 5.9 && position < 10);
  }
  const saved = page.waitForResponse(r => r.request().method() === 'PUT' && r.url().includes('/api/player/memory')
    && r.request().postDataJSON().position?.seconds >= 6);
  await video.evaluate(v => { v.currentTime = 6; });
  await page.waitForFunction(() => Array.from(document.querySelectorAll('video')).some(v => v.currentTime >= 6 && !v.seeking));
  await page.screenshot({path: artifacts + '/' + step + '-play.png'});
  await page.keyboard.press('Escape');
  assert.ok((await saved).ok());
  await target.waitFor();
  await page.locator('video').first().waitFor({state: 'hidden'});
}

async function extendLibrary() {
  await page.goto(origin + '/settings/library');
  const groups = page.locator('[data-library-block]');
  await groups.first().waitFor();
  assert.equal(await groups.count(), 1);
  await page.getByRole('button', {name: '添加媒体库', exact: true}).click();
  await groups.nth(1).locator('[data-library-head] input').first().fill('Summer');
  await groups.nth(1).locator('[data-library-folders] input:not([type=hidden])').first().fill(requiredEnv('PEACH_E2E_IMPORT_ROOT'));
  const reply = page.waitForResponse(r => r.url().endsWith('/api/configuration') && r.request().method() === 'POST');
  await page.locator('button[value=scan]').first().click();
  assert.equal((await (await reply).json()).saved, true);
  await page.waitForURL(origin + '/');
  const cards = page.locator('#grid [data-media-card]');
  await cards.filter({hasText: /Summer/}).first().waitFor();
  await cards.filter({hasText: /Peach Journey/}).first().waitFor();
  assert.equal(await cards.count(), 3);
}

async function cancel() {
  await page.goto(origin + '/tasks');
  const run = page.locator('[data-task-controls="' + requiredEnv('PEACH_E2E_RUN') + '"]');
  await run.getByRole('button', { name: '继续', exact: true }).waitFor();
  await page.screenshot({path: artifacts + '/paused.png'});
  await run.locator('[data-copy-key="tasks.control.action.cancel"]').click();
  const done = page.waitForResponse(r => r.url().endsWith('/control') && r.request().method() === 'POST');
  await page.getByRole('button', { name: '取消任务', exact: true }).last().click();
  assert.equal((await (await done).json()).run.status, 'cancelled');
  await run.waitFor({state: 'hidden'});
}

try {
  if (step === 'cancel') await cancel();
  else if (step === 'extend') await extendLibrary();
  else await playback();
  assert.deepEqual(errors, []);
} finally {
  await page.screenshot({path: artifacts + '/' + step + '-journey.png'});
  console.info((await page.locator('body').innerText()).slice(0, 450));
  await browser.close();
}
