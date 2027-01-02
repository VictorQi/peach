/* 保存目录、查看并继续首扫、搜索播放都使用同一份隔离配置和账本。 */
import assert from 'node:assert/strict';
import { access, mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import type { Locator } from 'playwright-core';
import { CONFIGURATION_ROUTE, launch, requiredEnv, visit, VIEWPORTS } from './harness.ts';

const browser = await launch();
const artifacts = '../build/agent-verification/native-media';
await mkdir(artifacts, { recursive: true });
const action = process.argv[2];
const hls = action === 'hls' || action === 'hls-buffered';
const secondSegment = Promise.withResolvers<void>();
const route = action.startsWith('scan-') ? '/data-cleanup#libraryProcessing'
  : action === 'ai-assistant' ? '/settings/ai'
  : action.startsWith('service-') ? '/settings/network#peachProxy'
  : action.startsWith('post-') ? '/posts/1'
  : (action === 'download-account' || action === 'browser-link') ? '/settings/downloads'
  : action === 'download-landing' ? '/jav?tab=wants'
  : action === 'download-settings' ? '/settings/downloads'
  : action === 'download-tasks' ? '/jav?tab=wants'
  : action === 'index-search' ? '/settings/subscriptions'
  : action === 'feed-new' ? '/performers/Lake%20Studio'
  : action === 'feed-subscribe' ? '/subscriptions?tab=add'
  : action === 'feed-check' ? '/subscriptions?tab=list'
  : action === 'follow-save' ? '/posts/1'
  : action === 'follow-cycle' ? '/subscriptions?tab=list'
  : action === 'follow-fields' ? '/settings/subscriptions'
  : action === 'follow-register' ? '/follow-manage?tab=add'
  : action === 'follow-binding' ? '/subscriptions?tab=add'
  : action === 'follow-author' ? '/performers?scope=online'
  : action === 'follow-history' ? '/follow'
  : action === 'review-later' ? '/review?category=creator_tags'
  : action === 'review-approve' ? '/review?category=creator_tags&queue=later'
  : action === 'share-preview' ? '/performers/73'
  : action === 'diagnostic-export' ? '/settings/diagnostics'
  : action === 'ledger-backup' ? '/settings/maintenance'
  : action === 'device-access' ? '/settings/network'
  : action === 'resource-clean' ? '/data-cleanup/resource-sync'
  : action === 'page-links' ? '/settings/library'
  : action === 'work-resources' ? '/works/259LUXU-891'
  : (action === 'jav-work' || action === 'work-clip') ? '/works/259LUXU-891'
  : action === 'dmm-catalog' ? '/jav?tab=online'
  : action === 'discoveries' ? '/jav?tab=discover'
  : action === 'new-releases' ? '/jav?tab=releases'
  : action === 'want-list' ? '/jav?tab=wants'
  : (action === 'upgrade-controls' || action === 'desktop-updates') ? '/settings/library?section=' + encodeURIComponent('应用与维护')
  : action === 'save' ? '/configuration' : (action === 'resume' || action.endsWith('-job')) ? '/tasks'
  : action === 'editions' ? '/?thumb=0&sort=new&dir=asc' : '/?thumb=0';
const opened = await visit(browser, route, VIEWPORTS[0], async page => {
  const origin = requiredEnv('PEACH_E2E_ORIGIN');
  assert.equal((await page.request.get(origin + '/api/items')).status(), 401);
  if (action === 'ledger-backup') {
    assert.equal((await page.request.get(origin + '/api/configuration/ledger-backups')).status(), 401);
  }
  if (action === 'follow-fields') {
    assert.equal((await page.request.get(origin + '/api/follow/credentials')).status(), 401);
    const rejected = await page.request.post(origin + '/api/follow/credential', {
      headers: { Origin: origin }, data: { provider: 'rule34xxx', values: {} },
    });
    assert.equal(rejected.status(), 401);
  }
  if (action === 'follow-history') {
    assert.equal((await page.request.get(origin + '/api/follow')).status(), 401);
    const denied = await page.request.post(origin + '/api/follow/status', {
      headers: { Origin: origin }, data: { item: 53, to: 'ignored', expected: 'new' },
    });
    assert.equal(denied.status(), 401);
  }
  if (action === 'new-releases') {
    assert.equal((await page.request.get(origin + '/api/jav/releases')).status(), 401);
    assert.equal((await page.request.get(origin + '/api/jav/discoveries/metadata')).status(), 401);
    const denied = await page.request.post(origin + '/api/jav/releases/metadata', {
      headers: { Origin: origin }, data: { action: 'start' },
    });
    assert.equal(denied.status(), 401);
  }
  const response = await page.request.post(origin + '/login', {
    headers: { Origin: origin }, form: { token: requiredEnv('PEACH_E2E_PASSWORD'), days: '0' },
  });
  assert.equal(response.status(), 200);
  assert.equal((await page.request.get(origin + '/api/items')).status(), 200);
  if (action === 'browser-link') {
    const script = await readFile(new URL('../../web/integrations/peach-jav.user.js', import.meta.url), 'utf8');
    await page.unroute('**/api/configuration/jav-browser/release');
    // 桥接页、设置和配对都走原服务。只给隔离浏览器提供脚本管理器的键值接口。
    page.on('framenavigated', async frame => {
      if (frame.url() !== origin + '/integrations/peach-userscript-bridge') return;
      await frame.waitForLoadState('domcontentloaded');
      await frame.evaluate(() => {
        Object.assign(window, {
          GM_getValue: (key: string, fallback: unknown) => JSON.parse(sessionStorage.getItem(key) ?? 'null') ?? fallback,
          GM_setValue: (key: string, value: unknown) => sessionStorage.setItem(key, JSON.stringify(value)),
        });
      });
      await frame.evaluate(script);
    });
  }
  if (action === 'post-video') {
    const saved = await page.request.get(origin + '/follow-stream?id=1&media=0');
    assert.equal(saved.status(), 200);
    assert.ok((await saved.body()).length > 1024);
  }
  if (action === 'new-releases') {
    const rejected = await page.request.post(origin + '/api/jav/releases/metadata', {
      headers: { Origin: 'https://other.invalid' }, data: { action: 'start' },
    });
    assert.equal(rejected.status(), 403);
    const status = await page.request.get(origin + '/api/jav/discoveries/metadata');
    assert.equal((await status.json()).metadata_job, null);
  }
});
const { page, problems } = opened;
try {
  if (action === 'page-links') {
    const form = page.getByRole('form', { name: '媒体库与目录', exact: true });
    await form.waitFor();
    const origin = new URL(page.url()).origin;
    const legacy = await page.goto(origin + '/configuration');
    assert.equal(legacy?.status(), 200);
    assert.equal(legacy?.request().redirectedFrom()?.url(), origin + '/configuration');
    assert.equal(new URL(page.url()).pathname, '/settings/library');
    await form.waitFor();
    assert.equal((await page.reload())?.status(), 200);
    await form.waitFor();
    assert.equal(new URL(page.url()).pathname, '/settings/library');
    await form.screenshot({ path: join(artifacts, 'page-links.png') });
  } else if (action === 'save') {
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
  } else if (action === 'review-later' || action === 'review-approve') {
    await reviewCreator();
  } else if (action.startsWith('service-')) {
    const origin = new URL(page.url()).origin;
    const health = await page.request.get(origin + '/healthz?ready=1');
    assert.equal(typeof (await health.json()).ready, 'boolean');
    const form = page.getByRole('form', { name: 'Peach 代理', exact: true });
    const website = form.getByRole('button', { name: /Peach 官网搜索/ });
    await website.waitFor();
    if (action === 'service-save') {
      await website.click();
      await page.getByRole('option', { name: '沿用 Peach 代理' }).click();
      const saved = page.waitForResponse(r => r.url() === origin + '/api/configuration/peach-proxy'
        && r.request().method() === 'POST');
      await form.locator('button[type=submit]').click();
      const response = await saved;
      assert.equal(response.status(), 200);
      assert.equal((await response.json()).website_mode, 'peach');
    }
    assert.match(await website.innerText(), /沿用 Peach 代理/);
    await form.screenshot({ path: join(artifacts, action + '.png') });
  } else if (action === 'share-preview') {
    await sharePreview();
  } else if (action === 'resource-clean') {
    await checkResources();
  } else if (action === 'work-clip') {
    await verifyClip();
  } else if (action === 'work-resources') {
    await verifyResources();
  } else if (action === 'diagnostic-export') {
    await verifyDiagnostics();
  } else if (action === 'ledger-backup') {
    await verifyLedgerBackup();
  } else if (action === 'device-access') {
    await verifyDeviceAccess();
  } else if (action === 'post-video') {
    await verifyPostVideo();
  } else if (action === 'post-gallery' || action === 'post-reorder') {
    await verifyPost();
  } else if (action === 'ai-assistant') {
    await verifyAssistant();
  } else if (action === 'browser-link') {
    await verifyBrowserLink();
  } else if (action === 'download-account') {
    await verifyAccountControls();
  } else if (action === 'download-landing') {
    await verifyLanding();
  } else if (action === 'download-settings') {
    await verifyChannelSettings();
  } else if (action === 'download-tasks') {
    await verifyDownloadTasks();
  } else if (action === 'index-search') {
    await verifyIndexSettings();
  } else if (action === 'feed-new') {
    await verifyNewTitles();
  } else if (action === 'feed-subscribe') {
    await verifySubscriptionSources();
  } else if (action === 'feed-check') {
    await verifySubscriptions();
  } else if (action === 'follow-save') {
    await verifySavedLink();
  } else if (action === 'follow-cycle') {
    await verifyFollowChecks();
  } else if (action === 'follow-fields') {
    await verifySourceFields();
  } else if (action === 'follow-register') {
    await verifyIntake();
  } else if (action === 'follow-binding') {
    await verifyBind();
  } else if (action === 'follow-author') {
    await verifyAuthor();
  } else if (action === 'follow-history') {
    await verifyHistory();
  } else if (action === 'jav-work') {
    await verifyDetail();
  } else if (action === 'dmm-catalog') {
    await verifyCatalog();
  } else if (action === 'discoveries') {
    await verifyDiscovery();
  } else if (action === 'new-releases') {
    await verifyReleases();
  } else if (action === 'want-list') {
    await verifyWants();
  } else if (action === 'upgrade-controls') {
    await upgradeControls();
  } else if (action === 'desktop-updates') {
    await verifyDesktopUpdates();
  } else if (action === 'browse-scanning') {
    await browseDuringScan();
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
  } else if (action === 'pause-job' || action === 'resume-job') {
    await restartableJob(action === 'pause-job' ? 'pause' : 'resume');
  } else if (action.startsWith('avatar-')) {
    await chooseAvatar();
  } else if (action.startsWith('source-')) {
    await sourceCollection();
  } else if (action.startsWith('scan-nfo') || action === 'scan-release-online') {
    await collectSidecar();
  } else if (action.startsWith('scan-')) {
    await scanFolder();
  } else if (action === 'personal' || action === 'personal-reopen') {
    await editPersonal(action === 'personal-reopen');
  } else if (action.startsWith('repair-')) {
    await repairMovie();
  } else if (action.startsWith('organize-')) {
    await organizeMovie();
  } else if (action.startsWith('orphan-')) {
    await recoverActivity();
  } else if (action === 'merge-profiles') {
    await mergeProfiles();
  } else if (action.startsWith('edit-')) {
    await editMovie();
  } else if (action === 'rules') {
    await applyFolderRule();
  } else if (action === 'taste') {
    await browseTaste();
  } else if (action === 'stats') {
    await browseStatistics();
  } else if (action === 'lists') {
    await browsePlaylists();
  } else if (action === 'portraits') {
    await portraits();
  } else if (action === 'editions') {
    await browseEditions();
  } else if (action === 'cancel-plan') {
    await closeWhilePlanning();
  } else if (action === 'catalog') {
    await catalogBrowse();
  } else if (action === 'external') {
    await page.goto(new URL('/assets/1', page.url()).href);
    await openExternal();
  } else if (action === 'continue') {
    await continueWatching();
  } else if (action === 'pictures') {
    await pictures();
  } else {
    assert.ok(action === 'play' || action === 'play-returned' || action === 'index-reopen' || action === 'seek' || hls || action === 'captions' || action === 'timeline' || action === 'history');
    if (action === 'history') await startLoudness();
    const gain = action === 'history' ? page.waitForResponse(async response => {
      if (new URL(response.url()).pathname !== '/api/playback-loudness' || !response.ok()) return false;
      return (await response.json()).status === 'ready';
    }).then(async response => (await response.json()).gain_db as number) : undefined;
    const slices = new Set<string>();
    if (hls) {
      if (action === 'hls') {
        // 先核对清单时间轴，再放行第二段。48 kHz 的最后一帧 AAC 会让 MSE 多报 16 毫秒。
        await page.route(url => /^\/stream\/hls\/\d+\/1\.ts$/.test(url.pathname), async route => {
          await secondSegment.promise;
          await route.continue();
        }, { times: 1 });
      }
      page.on('response', response => {
        const path = new URL(response.url()).pathname;
        if (/^\/stream\/hls\/\d+\/\d+\.ts$/.test(path) && response.ok()) slices.add(path);
      });
    }
    const query = page.locator('#q');
    await query.fill('fourthmovie');
    const found = page.waitForResponse(r => {
      const url = new URL(r.url());
      return url.pathname === '/api/items' && url.searchParams.get('q') === 'fourthmovie';
    });
    await query.press('Enter');
    const { items } = await (await found).json();
    assert.equal(items.length, 1);
    if (action === 'play-returned') assert.equal(items[0].id, 1);
    const visibleName = action === 'play-returned' ? /renamed\.mp4/ : /fourthmovie/i;
    const card = page.locator('#grid [data-media-card]').filter({ hasText: visibleName });
    await card.waitFor();
    await page.screenshot({ path: join(artifacts, 'search.png') });
    if (action === 'timeline') await hoverMovie(card);
    const manifest = hls ? page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/index.m3u8')) : null;
    const plan = hls
      ? page.waitForResponse(response => new URL(response.url()).pathname === '/api/stream-plan')
      : undefined;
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
    if (action === 'play-returned') await closePlayback();
    if (plan) {
      const first = await (await plan).json();
      assert.equal(first.protocol, 'hls');
      assert.equal(first.processing, 'transcode');
      assert.equal(first.segments, 2);
      assert.ok(manifest);
      const entries = (await (await manifest).text()).match(/^#EXTINF:.*$/gm);
      assert.deepEqual(entries, ['#EXTINF:6.000,', '#EXTINF:6.000,']);
      if (action === 'hls-buffered') {
        await page.waitForFunction(() => {
          const player = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
          return player && player.buffered.length > 0 && player.buffered.end(player.buffered.length - 1) >= 12;
        });
      }
      await seekAndResume(card, video, first.src);
      assert.equal(slices.size, 2);
    } else if (gain) {
      await recentPlayback(video, gain);
    } else if (action === 'timeline') {
      await timelinePreview(video);
    } else if (action === 'captions') {
      await importCaptions(card, video);
    } else if (action === 'index-reopen') {
      const duration = Number(requiredEnv('PEACH_E2E_REPAIRED_DURATION'));
      assert.ok(duration > 10);
      await seekAndResume(card, video, undefined, duration);
    } else if (action === 'seek') {
      await seekAndResume(card, video);
    }
  }
  assert.deepEqual(problems, []);
} catch (error) {
  await page.screenshot({ path: join(artifacts, 'failure.png'), mask: [page.locator('[data-local-playback] input')] });
  throw error;
} finally {
  secondSegment.resolve();
  await opened.close();
  await browser.close();
}

// 按住直到收到了实际的确认响应。浏览器繁忙时两秒的计时器可能晚于驱动的固定松键时间。
async function holdUntilConfirmed<T>(button: Locator, reply: Promise<T>) {
  await button.click({trial: true});
  await button.focus();
  await page.keyboard.down('Enter');
  try {
    return await reply;
  } finally {
    await page.keyboard.up('Enter');
  }
}

async function verifyClip() {
  const title = page.locator('[data-jav-info] h1');
  await title.waitFor();
  const origin = new URL(page.url()).origin;
  const detail=await (await page.request.get(origin+'/api/jav/detail?code=259LUXU-891')).json();
  assert.equal(detail.preview_count,2);
  assert.equal(detail.preview_state,'ready');
  const url=origin+detail.preview_video_url;
  const imageUrl=origin+'/jav-image?code=259LUXU-891&image=1';
  await page.getByRole('button',{name:'预览 2',exact:true}).click();
  const picture=page.getByRole('img',{name:'259LUXU-891 预览 2',exact:true});
  await picture.waitFor();
  await picture.evaluate(node=>(node as HTMLImageElement).decode());
  assert.equal(await picture.evaluate(node=>(node as HTMLImageElement).naturalWidth),640);
  await page.screenshot({path:join(artifacts,'source-still.png')});
  const image=await page.request.get(imageUrl);
  const head=await page.request.head(imageUrl);
  assert.equal(image.status(),200);
  assert.equal(head.status(),200);
  assert.equal(head.headers()['etag'],image.headers()['etag']);
  assert.equal(Number(head.headers()['content-length']),(await image.body()).length);
  assert.equal((await page.request.get(imageUrl,{headers:{'If-None-Match':image.headers()['etag']}})).status(),304);
  const movie=await page.request.get(url);
  assert.equal(movie.status(),200);
  const bytes=await movie.body();
  assert.ok(bytes.length>1024);
  const information=await page.request.head(url);
  assert.equal(information.status(),200);
  assert.equal(Number(information.headers()['content-length']),bytes.length);
  const seek=await page.request.get(url,{headers:{Range:'bytes=9-37'}});
  assert.equal(seek.status(),206);
  assert.deepEqual(await seek.body(),bytes.subarray(9,38));
  await page.locator('[data-jav-preview-toggle]').click();
  await page.waitForFunction(()=>{const v=document.querySelector<HTMLVideoElement>('[data-jav-video] video');return v && v.readyState>=1 && v.duration > 11;});
  const player=page.locator('[data-jav-video]');
  const el=player.locator('video.vjs-tech');
  assert.ok(await el.evaluate(node=>(node as HTMLVideoElement).paused));
  await el.evaluate(node=>{(node as HTMLVideoElement).muted=true});
  await player.getByRole('button',{name:'播放',exact:true}).click();
  await page.waitForFunction(()=>(document.querySelector<HTMLVideoElement>('[data-jav-video] video')?.currentTime || 0)>0.1);
  await player.hover();
  await player.getByRole('button',{name:'暂停',exact:true}).click();
  const slider = player.locator('.vjs-progress-control');
  const rect = await slider.boundingBox();
  assert.ok(rect && rect.width > 40);
  await page.mouse.move(rect.x + rect.width*0.15,rect.y+3);
  await page.mouse.down();
  await page.mouse.move(rect.x + rect.width*0.6,rect.y+3,{steps:6});
  await page.mouse.up();
  await page.waitForFunction(()=>{
    const v = document.querySelector<HTMLVideoElement>('[data-jav-video] video');
    return v && v.paused && !v.seeking && v.currentTime > 6 && v.currentTime < 8;
  });
  await page.screenshot({path:join(artifacts,'source-clip.png')});
  await page.locator('[data-jav-preview-toggle]').click();
  await el.waitFor({state:'detached'});
}

async function verifyDeviceAccess() {
  const origin = new URL(page.url()).origin;
  const devices = origin + '/api/configuration/access/sessions';
  const second = await browser.newContext({ locale: 'zh-CN' });
  try {
    const login = await second.newPage();
    await login.goto(origin + '/login?next=/settings/network');
    await login.locator('input[name="token"]').fill(requiredEnv('PEACH_E2E_PASSWORD'));
    await login.locator('form button[type="submit"]').click();
    await login.waitForURL(origin + '/settings/network');
    assert.equal((await second.request.get(devices)).status(), 200);
    await page.reload();
    const revoke = page.getByRole('button', { name: /^撤销 .+ 的登录$/ });
    await revoke.click();
    const result = page.waitForResponse(r => r.url() === devices + '/revoke' && r.request().method() === 'POST');
    await page.getByRole('button', { name: '撤销登录', exact: true }).click();
    const reply = await result;
    assert.equal(reply.status(), 200);
    assert.equal((await reply.json()).removed, 1);
    await revoke.waitFor({ state: 'detached' });
    assert.equal((await second.request.get(origin + '/api/items')).status(), 401);
    assert.equal((await page.request.get(origin + '/api/items')).status(), 200);
    const progress = origin + '/api/tutorial-progress';
    const campaign = (await (await page.request.get(progress)).json()).campaign;
    const saved = await page.request.post(progress, { headers: { Origin: origin }, data: {
      campaign, action: 'step', chapter: 'basics', step: 'search', skipped: false, next: 1,
    } });
    assert.equal(saved.status(), 200);
    assert.deepEqual((await (await page.request.get(progress)).json()).chapters.basics.read, ['search']);
  } finally {
    await second.close();
  }
}

async function verifyLedgerBackup() {
  const url = '/api/configuration/ledger-backups';
  const post = (name: string) => page.waitForResponse(r =>
    r.request().method() === 'POST' && new URL(r.url()).pathname === url + '/' + name);
  const section = page.locator('#ledgerBackups');
  const backup = post('backup');
  await section.getByRole('button', { name: '立即备份', exact: true }).click();
  assert.equal((await backup).status(), 200);
  await section.getByText(/^手动 · /).first().waitFor();
  const restore = section.getByRole('button', { name: '恢复', exact: true }).first();
  await restore.click();
  await page.getByRole('button', { name: '替换当前账本', exact: true }).waitFor();
  await page.getByRole('alertdialog').getByRole('button', { name: '取消', exact: true }).click();
  const read = async () => (await page.request.get(new URL(url, page.url()).href)).json();
  const before = await read();
  assert.equal(before.restore.status, 'idle');
  assert.equal(before.backup.status, 'complete');
  assert.equal(before.backups[0].source, 'manual');
  await restore.click();
  const confirm = post('restore');
  await page.getByRole('button', { name: '替换当前账本', exact: true }).click();
  const response = await confirm;
  assert.equal(response.status(), 200, await response.text());
  assert.deepEqual(response.request().postDataJSON(), { id: before.backups[0].id, confirm: true });
  await section.getByText(/自动 · 恢复前/).first().waitFor();
  const after = await read();
  assert.equal(after.restore.status, 'complete');
  assert.equal(after.backups[0].name, after.restore.saved);
  await section.screenshot({ path: join(artifacts, 'ledger-backup.png'), animations: 'disabled' });
}

async function verifyDiagnostics() {
  const origin = new URL(page.url()).origin;
  const report = page.locator('#diagnostics-report');
  const start = report.getByRole('button', { name: '下载诊断报告', exact: true });
  const exports = '/api/diagnostics/exports';
  const begin = async () => {
    const response = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === exports);
    await start.click();
    const reply = await response;
    assert.equal(reply.status(), 200);
    const { job_id, kind } = await reply.json();
    assert.match(job_id, /^[0-9a-f]{32}$/);
    assert.equal(kind, 'support');
    return job_id;
  };
  const first = await begin();
  await report.getByRole('button', { name: '取消导出', exact: true }).click();
  await report.getByText('导出已取消', { exact: true }).waitFor();
  assert.equal((await page.request.get(origin + exports + '/' + first + '/download')).status(), 404);
  const second = await begin();
  assert.notEqual(second, first);
  const link = report.getByRole('link', { name: '下载已生成的文件', exact: true });
  await link.waitFor();
  assert.equal(await link.getAttribute('href'), exports + '/' + second + '/download');
  await link.hover();
  await page.screenshot({ path: join(artifacts, 'diagnostics.png'), animations: 'disabled' });
  const saved = page.waitForEvent('download');
  await link.click();
  const download = await saved;
  assert.equal(download.suggestedFilename(), 'peach-support.zip');
  await download.saveAs(join(requiredEnv('PEACH_E2E_IMPORT_ROOT'), '..', 'support.zip'));

  for (const path of ['/api/diagnostics/startup', '/api/diagnostics/library?group=duration',
    '/api/app-feedback/environment', '/api/app-feedback/diagnostics']) {
    const response = await page.request.get(origin + path);
    assert.equal(response.status(), 200, path);
    if (path.endsWith('diagnostics') || path.endsWith('startup')) assert.equal(response.headers()['cache-control'], 'no-store');
  }
  const post = async (path: string, data: object) => page.request.post(origin + path, { headers: { Origin: origin }, data });
  const { items } = await (await page.request.get(origin + '/api/items?q=fourthmovie')).json();
  assert.equal(items.length, 1);
  const id = items[0].id;
  for (const ignore of [true, false]) {
    const edit = await post('/api/diagnostics/library/ignored', { group: 'duration', ids: [id], ignore });
    assert.deepEqual(await edit.json(), { ok: true });
  }
  const feedback = await post('/api/feedback', { id, kind: 'rate', value: 80 });
  assert.equal((await feedback.json()).rating, 80);
  const receipt = await post('/api/diagnostics/client-error', { message: 'synthetic-local', playback: {} });
  assert.equal((await receipt.json()).recorded, true);
  const disabled = await post('/api/app-feedback', { description: 'synthetic-disabled' });
  assert.equal(disabled.status(), 503);
  assert.deepEqual(problems, []);
}

async function verifyDesktopUpdates() {
  const form = page.getByRole('form', { name: '自动更新', exact: true });
  const toggle = form.getByRole('switch', { name: '自动检查新版本', exact: true });
  await toggle.waitFor();
  assert.equal(await toggle.isChecked(), true);
  await toggle.press('Space');
  const saved = page.waitForResponse(r => new URL(r.url()).pathname === '/api/configuration/automatic-updates'
    && r.request().method() === 'POST');
  await form.locator('button[type=submit]').click();
  const response = await saved;
  assert.equal(response.status(), 200);
  assert.equal((await response.json()).mode, 'off');
  await page.reload();
  await toggle.waitFor();
  assert.equal(await toggle.isChecked(), false);
  await form.scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(artifacts, 'desktop-updates.png'), animations: 'disabled' });
}

async function verifyResources() {
  const heading = page.locator('[data-jav-info] h1');
  await heading.waitFor();
  await page.evaluate(() => {
    const code = 'comment-resources:/api/jav/resources?code=259LUXU-891:259LUXU-891';
    const item = {protocol:'magnet', name:'旧缓存 XYZ-999', size:'5 GB', attributes:[]};
    const result = {state:'ready', items:[item], error:'', checked_at:null};
    localStorage.setItem('peach.want-resources.v3', JSON.stringify([{code,saved:Date.now(),result}]));
  });
  await page.reload();
  await heading.waitFor();
  const toggle = page.locator('[data-jav-resources] summary');
  const response = page.waitForResponse(r => new URL(r.url()).pathname==='/api/jav/resources');
  await toggle.click();
  const answer=await (await response).json();
  const rows=page.locator('[data-jav-resources] [data-resource-protocol]');
  await rows.first().waitFor();
  assert.deepEqual(answer.items.map((x:{name:string})=>x.name), ['259LUXU-891-CH FHD','259LUXU-891-CD1.mp4']);
  assert.deepEqual(answer.items[0].origins,['manko.fun','JavDB']);
  assert.equal(await rows.count(), 2);
  assert.equal(await page.getByText(/XYZ-999|LUXU-892/).count(), 0);
  const titles = rows.locator('[data-resource-title]');
  const visibleNames = ['259LUXU-891-CH FHD', '259LUXU-891-CD1.mp4'];
  assert.deepEqual(await titles.allTextContents(), visibleNames);
  const details = page.locator('[data-jav-resources] details[open] > .ui-fcollapse-settled').first();
  await details.waitFor();
  await details.evaluate(node => node.scrollIntoView({ block:'center', behavior:'instant' }));
  assert.ok(await titles.last().isVisible());
  assert.equal(await rows.getByRole('button', {name:'添加下载',exact:true}).filter({visible:true}).count(), 2);
  assert.ok(await rows.getByRole('button', {name:'添加下载',exact:true}).first().isDisabled());
  const hit = await rows.evaluateAll(entries => entries.map(row => {
    const title = row.querySelector('[data-resource-title]')!;
    const button = row.querySelector('[data-resource-actions] button')!;
    return [title,button].every(node => {
      const box = node.getBoundingClientRect();
      const painted = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
      return painted !== null && node.contains(painted);
    });
  }));
  assert.deepEqual(hit,[true,true]);
  await page.screenshot({path:join(artifacts,'resources-list.png'),animations:'disabled'});
  await page.reload();
  await heading.waitFor();
  await toggle.click();
  await rows.first().waitFor();
  assert.deepEqual(await titles.allTextContents(), visibleNames);
  assert.equal(await rows.count(), 2);
  assert.equal(await page.getByText(/XYZ-999|LUXU-892/).count(), 0);
}

async function verifyPost() {
  const changed=action==='1'||action==='post-reorder';
  const width=changed?720:480;
  const frame=page.locator('#stage [data-follow-detail-media="image"] [data-follow-detail-poster]').first();
  await frame.waitFor();
  await frame.evaluate(node=>(node as HTMLImageElement).decode());
  const data=await( await page.request.get(new URL('/api/follow?item=1',page.url()).href)).json();
  const media=data.groups[0].primary.media_items;
  assert.equal(media[0].name,changed?'hill.jpg':'lake.jpg');
  const origin=new URL(page.url()).origin;
  const bytes=await page.request.get(origin+'/follow-stream?id=1&media=0');
  const picture=await page.request.get(origin+'/follow-image?id=1&media=0');
  const head=await page.request.head(origin+'/follow-image?id=1&media=0');
  assert.equal(head.status(),200);
  assert.equal(picture.status(),200);
  assert.equal(bytes.status(),200);
  assert.equal(Number(head.headers()['content-length']),(await picture.body()).length);
  assert.deepEqual(await bytes.body(),await picture.body());
  const natural=await frame.evaluate(node=>(node as HTMLImageElement).naturalWidth);
  assert.equal(natural,width);
  await page.screenshot({path:join(artifacts,changed?'post-after-swap.png':'post-before-swap.png')});
  const hide = page.locator('#stage [data-follow-media-hide="0"]');
  const send = () => page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/media/hide'&&r.request().method()==='POST');
  const hiding=send();
  await hide.click();
  const hidden=await hiding;
  assert.equal(hidden.status(),200);
  assert.equal(hidden.request().postDataJSON().revision,media[0].revision);
  assert.match(media[0].revision,/^[a-f0-9]{64}$/);
  const restore = page.locator('#stage [data-follow-media-restore="0"]');
  await restore.waitFor();
  const restoring=send();
  await restore.click();
  await restore.waitFor({state:'detached'});
  assert.equal((await restoring).request().postDataJSON().revision,media[0].revision);
  const late=await page.request.post(origin+'/api/follow/media/hide',{headers:{Origin:origin},
    data:{item:1,media:0,hidden:true,revision:media[1].revision}});
  assert.equal(late.status(),409);
  const learned=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/image-dims'&&r.request().method()==='POST');
  await page.goto(origin+'/follow?media=images');
  await page.locator('[data-follow-list] [data-follow-item="1"]').first().waitFor();
  const written = await learned;
  const sample = written.request().postDataJSON().entries;
  assert.equal(written.status(),200);
  assert.deepEqual(sample,[{item:1,media:0,revision:media[0].revision,width,height:changed ? 405 : 320}]);
  assert.equal((await written.json()).learned,1);
  const after=await (await page.request.get(origin+'/api/follow?item=1')).json();
  const first=after.groups[0].primary.media_items[0];
  assert.equal(first.width,width);
  assert.equal(first.height,changed ? 405 : 320);
  assert.equal(first.revision,media[0].revision);
  await page.screenshot({path:join(artifacts,changed?'post-list-second.png':'post-list-first.png')});
}

async function verifyPostVideo() {
  const player=page.locator('#stage [data-follow-detail-media="video"]');
  const video=player.locator('.video-js video.vjs-tech');
  await video.waitFor({state:'attached'});
  await page.waitForFunction(()=>Number(document.querySelector<HTMLVideoElement>('#stage video.vjs-tech')?.duration)>11);
  await video.evaluate(node=>{(node as HTMLVideoElement).muted=true});
  const origin=new URL(page.url()).origin;
  const cover = await page.request.get(origin+'/follow-cover?id=1');
  const detailCover = await page.request.get(origin+'/follow-cover?id=1&media=0');
  const coverHead = await page.request.head(origin+'/follow-cover?id=1');
  assert.equal(cover.status(),200);
  assert.equal(cover.headers()['content-type'],'image/jpeg');
  assert.equal(coverHead.status(),200);
  assert.deepEqual(await detailCover.body(),await cover.body());
  assert.equal(Number(coverHead.headers()['content-length']),(await cover.body()).length);
  const pixel = await page.evaluate(async () => {
    const image = new Image();
    image.src='/follow-cover?id=1';
    await image.decode();
    const surface=document.createElement('canvas');
    surface.width=16; surface.height=12;
    const context=surface.getContext('2d')!;
    context.drawImage(image,0,0,16,12);
    const rgba=context.getImageData(0,0,16,12).data;
    return [image.naturalWidth,image.naturalHeight,rgba.some((v,i)=>i%4!==3 && v>64)];
  });
  assert.ok(Number(pixel[0])>400 && Number(pixel[1])>300 && pixel[2]);
  const qual = await page.request.get(origin+'/follow-qualities?id=1');
  assert.equal(qual.status(),200);
  const url=origin+'/follow-stream?id=1&media=0';
  const movie=await page.request.get(url);
  const bytes=await movie.body();
  const head=await page.request.head(url);
  const seek=await page.request.get(url,{headers:{Range:'bytes=100-380'}});
  assert.equal(movie.status(),200);
  assert.equal(head.status(),200);
  assert.equal(seek.status(),206);
  assert.deepEqual(await seek.body(),bytes.subarray(100,381));
  assert.equal((await qual.json()).size,bytes.length);
  const started=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/play');
  const activity=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/activity');
  await player.getByRole('button',{name:'播放',exact:true}).click();
  const startResponse = await started;
  const entryKey = startResponse.request().postDataJSON().entry_key;
  assert.match(entryKey, /^[0-9a-f]{64}$/);
  const status=await startResponse.json();
  assert.equal(status.status,'seen');
  await page.waitForFunction(()=>(document.querySelector<HTMLVideoElement>('#stage video.vjs-tech')?.currentTime||0)>1.1);
  await player.hover();
  await player.getByRole('button',{name:'暂停',exact:true}).click();
  const ping = await activity;
  assert.equal(ping.request().postDataJSON().entry_key,entryKey);
  const receipt=await ping.json();
  assert.ok(receipt.play_seconds>0 && receipt.max_reached>0);
  const slider=player.locator('.vjs-progress-control');
  const rect=await slider.boundingBox();
  assert.ok(rect && rect.width>40);
  await page.mouse.move(rect.x+rect.width*.10,rect.y+3);
  await page.mouse.down();
  await page.mouse.move(rect.x+rect.width*.6,rect.y+3,{steps:8});
  await page.mouse.up();
  await page.waitForFunction(()=>{
    const v=document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return v && v.paused && !v.seeking && v.currentTime>6 && v.currentTime<8;
  });
  await page.screenshot({path:join(artifacts,'post-video.png')});
  await player.getByRole('button',{name:'关闭',exact:true}).click();
  await video.waitFor({state:'detached'});
}

async function verifyAssistant() {
  const origin = new URL(page.url()).origin;
  const root = '/api/ai-library';
  const post = (suffix: string) => page.waitForResponse(r =>
    r.request().method() === 'POST' && new URL(r.url()).pathname === root + suffix);
  const button = (name: string) => page.getByRole('button', {name, exact:true});
  const provider = page.getByRole('form', {name:'DeepSeek', exact:true});
  const models = post('/connections/models');
  await provider.locator('input[type="password"]').fill('offline-fixture-key');
  assert.equal((await models).status(), 200);
  const verified = post('/connections/verify');
  await provider.getByRole('button', {name:'验证连接', exact:true}).click();
  assert.equal((await verified).status(), 200);
  const saved = post('/connections');
  await provider.getByRole('button', {name:'保存配置', exact:true}).click();
  const snapshot = await (await saved).json();
  assert.equal(snapshot.providers.find((item:{id:string}) => item.id === 'deepseek').configured, true);
  assert.equal(JSON.stringify(snapshot).includes('offline-fixture-key'), false);
  await page.waitForFunction(() => document.querySelector<HTMLInputElement>('form[aria-label="DeepSeek"] input[type="password"]')?.value === '');
  await button('添加自定义任务').click();
  const name = page.getByRole('textbox', {name:'任务名称'});
  await name.fill('摘要样例');
  await page.getByRole('textbox', {name:'任务提示词'}).fill('Summarize the supplied note.');
  const created = post('/custom-tasks');
  await page.locator('form').filter({has:name}).getByRole('button', {name:'保存配置', exact:true}).click();
  const {id} = await (await created).json();
  assert.match(id, /^fixed-[a-f0-9]{32}$/);
  await page.goto(origin+'/ai');
  const composer = page.locator('[data-ai-search-compose]');
  await composer.getByRole('combobox', {name:'问 Peach 使用问题，或处理馆藏'}).fill('查找示例');
  const plan = post('/search-plan');
  await button('发送').click();
  const reply = await plan;
  assert.equal(reply.status(), 200);
  assert.equal(reply.headers()['cache-control'], 'no-store');
  assert.equal(reply.request().postDataJSON().use_model, true);
  assert.deepEqual((await reply.json()).filters, {q:'fourthmovie'});
  const transcript = page.locator('[data-ai-search-transcript]');
  await transcript.getByText('fourthmovie.mp4', {exact:true}).waitFor();
  await button('馆藏工具').click();
  await page.getByRole('menuitem', {name:'摘要样例', exact:true}).click();
  await composer.getByRole('textbox').fill('sample');
  const run = post('/custom-tasks/run');
  await button('运行自定义任务').click();
  const answer = await run;
  assert.equal(answer.request().postDataJSON().id, id);
  assert.equal((await answer.json()).answer, '离线摘要已生成');
  const summary = transcript.getByText('离线摘要已生成', {exact:true});
  await summary.waitFor();
  await summary.evaluate(node => node.scrollIntoView({block:'center', behavior:'instant'}));
  await page.screenshot({path:join(artifacts,'ai-summary.png'), animations:'disabled'});
  const send = (suffix:string, data:Record<string,unknown>) => page.request.post(origin+root+suffix,
    {headers:{Origin:origin}, data});
  await page.goto(origin+'/settings/ai');
  const removed = post('/connections');
  await provider.getByRole('button', {name:'移除 API Key', exact:true}).click();
  const removal = await removed;
  assert.equal(removal.status(),200);
  assert.equal((await removal.json()).providers.find((item:{id:string}) => item.id === 'deepseek').configured,false);
  assert.equal((await send('/custom-tasks/run',{id,text:'ignored'})).status(),400);
  const local = await send('/search-plan',{assistant:true, use_model:false, query:'fourthmovie', scope:'library'});
  assert.deepEqual((await local.json()).filters, {q:'fourthmovie'});
}

async function verifyBrowserLink() {
  const origin = new URL(page.url()).origin;
  const region = page.getByRole('region', { name: '浏览器添加 JAV', exact: true });
  const connect = region.getByRole('button', { name: '连接此浏览器' });
  await region.locator('[data-userscript-status] [data-copy-key$=".status"]:not([data-copy-key*=".checking."])').waitFor();
  assert.deepEqual(problems, []);
  const badge = await region.locator('[data-userscript-status] [data-copy-key$=".status"]').first().getAttribute('data-copy-key');
  assert.equal(badge, 'userscript.unpaired.status');
  const actions: string[] = [];
  page.on('request', req => {
    if (new URL(req.url()).pathname === '/api/configuration/jav-browser' && req.method() === 'POST') {
      actions.push(req.postDataJSON().action);
    }
  });
  page.once('dialog', dialog => dialog.dismiss());
  await connect.click();
  await region.getByText('已取消连接。', { exact: true }).waitFor();
  assert.deepEqual(actions, ['pair']);
  page.once('dialog', dialog => dialog.accept());
  await connect.click();
  const connected = region.locator('[data-userscript-status]').getByText('已连接', { exact: true });
  await connected.waitFor();
  assert.deepEqual(actions, ['pair', 'pair', 'confirm', 'activate']);
  await page.reload();
  await connected.waitFor();
  const identify = async () => {
    const token = await page.evaluate(() => JSON.parse(sessionStorage.getItem('peach.jav.pairing')!).token);
    const result = await page.request.get(origin + '/api/jav-browser/identify', {
      params: { source_url: 'https://video.dmm.co.jp/av/content/?id=ssis00519' },
      headers: { Authorization: 'Bearer ' + token },
    });
    return [result.status(), (await result.json()).code ?? null];
  };
  assert.deepEqual(await identify(), [200, 'SSIS-519']);
  assert.equal((await page.request.get(origin + '/api/jav-browser/active')).status(), 401);
  await region.getByRole('button', { name: '断开所有浏览器' }).click();
  await region.getByText('未启用', { exact: true }).waitFor();
  assert.deepEqual(await identify(), [401, null]);
  assert.equal(actions.at(-1), 'disable');
}

async function verifyAccountControls(){
  const origin=new URL(page.url()).origin;
  const path='/api/configuration/downloads/pikpak';
  const read=async()=>{
    const result=await page.request.get(origin+path+'/browser-login');
    assert.equal(result.status(),200);
    return result.json();
  };
  const form=page.locator('form').filter({has:page.locator('[data-settings-field="username"]')}).first();
  const click=async(name:string,suffix:string)=>{
    const [reply]=await Promise.all([
      page.waitForResponse(r=>new URL(r.url()).pathname===path+'/'+suffix&&r.request().method()==='POST'),
      form.getByRole('button',{name,exact:true}).click(),
    ]);
    assert.equal(reply.status(),200);
    const data=await reply.json();
    assert.equal(JSON.stringify(data).includes('offline-form-only'),false);
    return data;
  };
  await form.waitFor();
  const start=await click('用浏览器登录','browser-login');
  assert.equal(start.pikpak_browser.state,'waiting');
  assert.equal(await form.getByRole('button',{name:'登录',exact:true}).isDisabled(),true);
  assert.equal((await read()).pikpak_browser.state,'waiting');
  await page.reload();
  await form.getByRole('button',{name:'取消',exact:true}).waitFor();
  await page.screenshot({path:join(artifacts,'account-wait.png')});
  const observed=page.waitForRequest(req=>new URL(req.url()).pathname===path+'/browser-login/cancel'&&req.method()==='POST');
  const stop=await click('取消','browser-login/cancel');
  assert.match(start.pikpak_browser.request_id,/^[a-f0-9]{32}$/);
  assert.equal((await observed).postDataJSON().request_id,start.pikpak_browser.request_id);
  assert.equal(stop.pikpak_browser.state,'cancelled');
  await form.getByRole('button',{name:'用浏览器登录',exact:true}).waitFor();
  await form.locator('[data-settings-field="username"] input').fill('Lake Example');
  await form.locator('[data-settings-field="password"] input').fill('offline-form-only');
  const confirmed=await click('登录','login');
  assert.equal(confirmed.ok,true);
  await page.getByRole('button',{name:'登出',exact:true}).waitFor();
  assert.equal((await read()).pikpak.logged_in,true);
  const [exit]=await Promise.all([
    page.waitForResponse(r=>new URL(r.url()).pathname===path+'/logout'&&r.request().method()==='POST'),
    page.getByRole('button',{name:'登出',exact:true}).click(),
  ]);
  assert.equal(exit.status(),200);
  await form.waitFor();
  assert.equal((await read()).pikpak.logged_in,false);
  assert.equal(await form.locator('[data-settings-field="username"] input').inputValue(),'');
  assert.equal(await form.locator('[data-settings-field="password"] input').inputValue(),'');
  await page.screenshot({path:join(artifacts,'account-exit.png')});
}

async function verifyLanding() {
  const origin=new URL(page.url()).origin;
  const endpoint='/api/downloads';
  const run = async (key:string,code:string)=>{
    await page.goto(origin+'/jav?tab=wants');
    await page.getByRole('button',{name:'查找资源',exact:true}).first().click();
    const form=page.getByRole('form',{name:'提交下载',exact:true});
    await form.waitFor();
    await form.locator('input').first().fill('magnet:?xt=urn:btih:'+key.repeat(40));
    await form.locator('input').last().fill(code);
    const [result] = await Promise.all([
      page.waitForResponse(r=>new URL(r.url()).pathname===endpoint && r.request().method()==='POST'),
      page.getByRole('button',{name:'提交下载',exact:true}).click(),
    ]);
    assert.equal(result.status(),200);
    const initial = (await result.json()).task;
    assert.equal(initial.display_code,code);
    await form.waitFor({state:'detached'});
    await page.goto(origin+'/tasks');
    const item=page.locator('#cloudDownloads [data-download-id="'+initial.id+'"]');
    await item.waitFor();
    const deadline=Date.now()+18000;
    let latest=initial;
    const seen=new Set<string>();
    do {
      const response=await page.request.get(origin+endpoint);
      assert.equal(response.status(),200);
      const records=await response.json();
      latest=records.tasks.find((row:{id:number})=>row.id===initial.id);
      seen.add(latest.state+'/'+latest.postprocess_state);
      if(latest.state==='failed'||latest.postprocess_state==='failed'||latest.postprocess_state==='complete')break;
      await new Promise(resolve=>setTimeout(resolve,180));
    }while(Date.now()<deadline);
    assert.ok(seen.size>0);
    assert.equal(latest.display_code,code);
    await page.reload();
    await item.waitFor();
    await item.scrollIntoViewIfNeeded();
    await page.screenshot({path:join(artifacts,'landing-'+key+'.png')});
    return latest;
  };
  const correct = await run('3','PCHX-702');
  assert.equal(correct.state,'ingested');
  assert.equal(correct.asset_id,1);
  assert.equal(correct.postprocess_state,'complete');
  const wrong = await run('4','PCHX-7024');
  assert.equal(wrong.state,'failed');
  assert.equal(wrong.failure,'mismatch');
  assert.equal(wrong.asset_id,null);
  assert.equal(wrong.postprocess_state,'not_requested');
}

async function verifyChannelSettings() {
  const origin = new URL(page.url()).origin;
  const path = '/api/configuration/downloads';
  const submit = (suffix:string,data:Record<string,unknown>) =>
    page.request.post(origin+path+suffix,{headers:{Origin:origin},data});
  const saved = async (suffix:string) => {
    const response = await page.request.get(origin+path+suffix);
    assert.equal(response.status(),200);
    return response.json();
  };
  const click = async (form:ReturnType<typeof page.locator>, name:string, suffix:string) => {
    const [reply] = await Promise.all([
      page.waitForResponse(r=>new URL(r.url()).pathname===path+suffix && r.request().method()==='POST'),
      form.getByRole('button',{name,exact:true}).click(),
    ]);
    assert.equal(reply.status(),200);
    return reply.json();
  };
  const legacy = await submit('',{wait_hours:36});
  assert.equal(legacy.status(),200);
  assert.equal((await legacy.json()).config.wait_hours,36);
  await page.reload();
  const cloud = page.locator('form').filter({has:page.locator('[data-settings-field="hours"]')}).first();
  const local = page.locator('form').filter({has:page.locator('[data-settings-field="savePath"]')}).first();
  const address = cloud.getByRole('textbox',{name:'CloudDrive2 地址',exact:true});
  await address.waitFor();
  assert.equal((await saved('/clouddrive/local')).address,'http://127.0.0.1:64012');
  await page.waitForFunction(() => Array.from(document.querySelectorAll<HTMLInputElement>('[data-settings-field="address"] input'))
    .some(field => field.value === 'http://127.0.0.1:64012'));
  assert.equal(await address.inputValue(),'http://127.0.0.1:64012');
  const token = cloud.getByRole('textbox',{name:'CloudDrive2 API 令牌',exact:true});
  await token.fill('offline-ui-sample');
  const checked = await click(cloud,'检查连接','/check');
  assert.equal(checked.suggested_target.exists,false);
  const next = await click(cloud,'新建这个目录','/folder');
  assert.equal(next.folder.path,'/Library/Incoming');
  const hours = cloud.getByRole('textbox',{name:'等待上限（小时）',exact:true});
  await hours.fill('48');
  await hours.press('Tab');
  const update = page.waitForRequest(r=>new URL(r.url()).pathname===path+'/cloud/save');
  const setting = await click(cloud,'保存配置','/cloud/save');
  assert.match((await update).postDataJSON().channel_key,/^[a-f0-9]{64}$/);
  assert.equal(setting.config.targets['115'],'/Library/Incoming');
  assert.equal(setting.config.wait_hours,48);
  assert.equal(JSON.stringify(setting).includes('offline-ui-sample'),false);
  await page.waitForFunction(()=>document.querySelector<HTMLInputElement>('[data-settings-field="token"] input')?.value==='');
  await page.screenshot({path:join(artifacts,'channel-cloud.png')});
  assert.equal((await saved('/check')).ok,true);
  const client = await click(local,'检查连接','/qbittorrent/check');
  assert.equal(client.ok,true);
  assert.equal(client.save_path,'B:/Movies');
  // 下载器的盘符和服务器实际的临时媒体根可以不同，按用户路径明确选择映射。
  assert.equal(setting.local_roots.length,1);
  const root = setting.local_roots[0].root;
  await local.locator('[data-settings-field="mediaRoot"] button[aria-haspopup="listbox"]').click();
  await page.getByRole('option').filter({hasText:root}).click();
  const apply = page.waitForRequest(r=>new URL(r.url()).pathname===path+'/local/qbittorrent/save');
  const result = await click(local,'保存配置','/local/qbittorrent/save');
  assert.equal((await apply).postDataJSON().channel_key,setting.channel_keys.qbittorrent);
  assert.equal(result.channel_keys.cloud,setting.channel_keys.cloud);
  assert.notEqual(result.channel_keys.qbittorrent,setting.channel_keys.qbittorrent);
  assert.equal(result.qbittorrent.save_path,'B:/Movies');
  assert.equal(result.qbittorrent.media_root,root);
  assert.equal(result.config.wait_hours,48);
  await page.screenshot({path:join(artifacts,'channel-local.png')});
  assert.equal((await saved('/qbittorrent/check')).save_path,'B:/Movies');
  const latest = await submit('',{wait_hours:72});
  assert.equal(latest.status(),200);
  const old=await submit('/cloud/save',{wait_hours:24,channel_key:setting.channel_keys.cloud});
  assert.equal(old.status(),409);
  await page.reload();
  await hours.waitFor();
  assert.equal((await hours.inputValue()).replace(/\D/g,''),'72');
}

async function verifyDownloadTasks() {
  const origin=new URL(page.url()).origin;
  const endpoint='/api/downloads';
  const post=(suffix='')=>page.waitForResponse(r=>new URL(r.url()).pathname===endpoint+suffix&&r.request().method()==='POST');
  await page.getByRole('button',{name:'查找资源',exact:true}).first().click();
  const form=page.getByRole('form',{name:'提交下载',exact:true});
  await form.waitFor();
  await form.locator('input').first().fill('magnet:?xt=urn:btih:'+'1'.repeat(40));
  await form.locator('input').last().fill('SSIS-950C');
  const posted=post();
  await page.getByRole('button',{name:'提交下载',exact:true}).click();
  const send=await posted;
  assert.equal(send.status(),200);
  const data=await send.json();
  assert.equal(data.task.display_code,'SSIS-950C');
  const attempt=data.task.attempt_key;
  assert.match(attempt,/^[0-9a-f]{64}$/);
  assert.equal(data.outcome,'submitted');
  await form.waitFor({state:'detached'});
  await page.goto(origin+'/tasks');
  const panel=page.locator('#cloudDownloads');
  const second=panel.locator('[data-download-id="2"]');
  const stop=second.getByRole('button',{name:'取消',exact:true});
  await stop.waitFor();
  await page.screenshot({path:join(artifacts,'download-pending.png')});
  const cancel=post('/cancel');
  await stop.click();
  const reply=await cancel;
  assert.equal(reply.status(),200);
  assert.deepEqual(reply.request().postDataJSON(),{id:2,attempt_key:attempt});
  const stopped=(await reply.json()).task;
  assert.equal(stopped.state,'cancelled');
  assert.equal(stopped.attempt_key,attempt);
  const retry=second.getByRole('button',{name:'重新提交',exact:true});
  await retry.waitFor();
  const reload=post();
  await retry.click();
  const resumed=await reload;
  assert.equal(resumed.status(),200);
  assert.equal(resumed.request().postDataJSON().attempt_key,attempt);
  const current=(await resumed.json()).task;
  assert.equal(current.id,2);
  assert.notEqual(current.attempt_key,attempt);
  const stale=await page.request.post(origin+'/api/downloads/cancel',{headers:{Origin:origin},data:{id:2,attempt_key:attempt}});
  assert.equal(stale.status(),409);
  await stop.waitFor();
  const first=panel.locator('[data-download-id="1"]');
  const next=post('/postprocess');
  await first.getByRole('button',{name:'重试入库后整理',exact:true}).click();
  const complete=await next;
  assert.equal(complete.request().postDataJSON().id,1);
  assert.match(complete.request().postDataJSON().attempt_key,/^[0-9a-f]{64}$/);
  assert.equal(complete.status(),200);
  assert.equal((await complete.json()).task.postprocess_state,'complete');
  await page.reload();
  await stop.waitFor();
  const list=await(await page.request.get(origin+endpoint+'?limit=5')).json();
  assert.deepEqual(list.tasks.map((task:{id:number;state:string;postprocess_state:string})=>[task.id,task.state,task.postprocess_state]),
    [[2,'submitted','not_requested'],[1,'ingested','complete']]);
  await page.screenshot({path:join(artifacts,'download-complete.png')});
}

async function verifyIndexSettings() {
  const origin=new URL(page.url()).origin;
  const section=page.getByRole('form',{name:'资源搜索',exact:true});
  const endpoint='/api/configuration/indexers';
  const initial=await page.request.get(origin+endpoint);
  assert.equal(initial.status(),200);
  const original=await initial.json();
  assert.deepEqual(original.indexers,[]);
  assert.match(original.revision,/^[0-9a-f]{64}$/);
  await section.getByRole('button',{name:'添加索引器',exact:true}).click();
  await section.getByRole('textbox',{name:/名称/}).first().fill('Local Fixture');
  const urlInput=section.getByRole('textbox',{name:/Torznab 地址/}).first();
  const draft=section.locator('input[type="password"]').first();
  await urlInput.fill('https://draft.test/api');
  await draft.fill('offline-form-only');
  await urlInput.fill('https://fixture.test/api');
  assert.equal(await draft.inputValue(),'');
  const written=page.waitForResponse(r=>new URL(r.url()).pathname===endpoint&&r.request().method()==='POST');
  await section.getByRole('button',{name:'保存配置',exact:true}).click();
  const response=await written;
  assert.equal(response.status(),200);
  const saved=await response.json();
  assert.equal(response.request().postDataJSON().revision,original.revision);
  assert.notEqual(saved.revision,original.revision);
  const stale=await page.request.post(origin+endpoint,{headers:{Origin:origin},data:{indexers:[],revision:original.revision}});
  assert.equal(stale.status(),409);
  assert.equal(saved.indexers.length,1);
  assert.equal(saved.indexers[0].name,'Local Fixture');
  assert.equal(saved.indexers[0].enabled,true);
  assert.equal(saved.indexers[0].api_key_set,false);
  await page.reload();
  await section.getByText('Local Fixture',{exact:true}).first().waitFor();
  await page.screenshot({path:join(artifacts,'indexer-saved.png')});
  await page.goto(origin+'/jav?tab=wants');
  await page.getByRole('button',{name:'查找资源',exact:true}).first().click();
  const form=page.getByRole('form',{name:'查找资源',exact:true});
  const search=async(code:string,name:string)=>{
    const field=form.locator('input').first();
    await field.fill(code);
    const request=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/resources/search');
    await field.press('Enter');
    const result=await request;
    const data=await result.json();
    assert.equal(data.state,'ready');
    assert.equal(result.status(),200);
    assert.equal(data.items.length,1);
    assert.equal(data.items[0].name,name);
    assert.deepEqual(data.items[0].origins,['Local Fixture']);
    await form.getByText(name,{exact:false}).first().waitFor();
  };
  await search('SSIS-950C','SSIS-950C Full 1080p');
  await page.screenshot({path:join(artifacts,'indexer-letter.png')});
  await search('FC2-PPV-1234567','FC2-PPV-1234567 Full 720p');
  await page.screenshot({path:join(artifacts,'indexer-digits.png')});
  assert.equal(await form.locator('img[src*="local+fixture"]').count(),0);
  await page.keyboard.press('Escape');
  await form.waitFor({state:'detached'});
}

async function verifyNewTitles(){
  const origin=new URL(page.url()).origin;
  const card=(id:number)=>page.locator('[data-feed-new] [data-feed-id="'+id+'"]');
  const list=async()=> {
    const response=await page.request.get(origin+'/api/feeds/discoveries?entity=71');
    assert.equal(response.status(),200);
    return (await response.json()).items;
  };
  const apply=async(id:number,action:string)=>{
    await card(id).hover();
    const receipt=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/feeds/discovery'&&r.request().method()==='POST');
    await card(id).locator('[data-feed-action="'+action+'"]').click();
    const response=await receipt;
    const body=response.request().postDataJSON();
    assert.equal(body.action,action);
    assert.deepEqual(body.ids,[id]);
    const row=first.find((item:{id:number})=>item.id===id);
    assert.match(row.entry_key,/^[a-f0-9]{64}$/);
    assert.deepEqual(body.entries,{[id]:row.entry_key});
    return response;
  };
  const first=await list();
  assert.deepEqual(first.map((item:{code:string})=>item.code),['PCHX-312','PCHX-311','SSIS-950C']);
  await card(1).waitFor();
  assert.equal((await apply(1,'want')).status(),200);
  await card(1).locator('[data-feed-action="unwant"]').waitFor();
  assert.equal((await list()).find((r:{id:number})=>r.id===1).wanted,true);
  await page.screenshot({path:join(artifacts,'new-titles.png')});
  const mode=page.locator('#selectMode');
  await mode.click();
  for(const id of [2,3,1])await card(id).locator('.feednewopen').click();
  const dock=page.locator('[aria-label="所选新作操作"]').first();
  await dock.waitFor();
  const event=()=>page.waitForResponse(r=>new URL(r.url()).pathname==='/api/feeds/discovery'&&r.request().method()==='POST');
  const [batch]=await Promise.all([event(),dock.getByRole('button',{name:'加入想要',exact:true}).click()]);
  const versions = {3:first[0].entry_key,2:first[1].entry_key};
  assert.deepEqual(batch.request().postDataJSON(),{action:'want',ids:[3,2],entries:versions,only_new:true});
  assert.deepEqual((await batch.json()).changed_ids,[3,2]);
  assert.equal(batch.status(),200);
  const [undo]=await Promise.all([event(),page.getByRole('button',{name:'撤销',exact:true}).last().click()]);
  assert.deepEqual(undo.request().postDataJSON(),{action:'unwant',ids:[3,2],entries:versions,only_new:false});
  assert.equal((await undo.json()).affected,2);
  assert.equal(undo.status(),200);
  if(await mode.getAttribute('aria-pressed')==='true')await mode.click();
  await page.reload();
  await card(2).waitFor();
  assert.deepEqual((await list()).map((r:{wanted:boolean})=>r.wanted),[false,false,true]);
  assert.equal((await apply(2,'read')).status(),200);
  await page.locator('[data-feed-new] [data-feed-id="2"].isread').waitFor();
  assert.equal((await apply(3,'ignore')).status(),200);
  await card(3).waitFor({state:'detached'});
  await page.reload();
  await card(2).waitFor();
  await card(1).locator('[data-feed-action="unwant"]').waitFor({state:'attached'});
  assert.equal(await card(3).count(),0);
  const stale=await page.request.post(origin+'/api/feeds/discovery',{headers:{Origin:origin},
    data:{action:'ignore',ids:[2],entries:{2:first[0].entry_key}}});
  assert.equal(stale.status(),409);
  const remaining=await list();
  assert.equal(remaining.length,2);
  assert.equal(remaining.find((r:{id:number})=>r.id===2).read,true);
  await page.screenshot({path:join(artifacts,'new-titles-reloaded.png')});
}

async function verifySubscriptionSources() {
  const origin=new URL(page.url()).origin;
  const wait=(path:string,verb='GET')=>page.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()===verb);
  const post=()=>wait('/api/feeds/source','POST');
  const panel=page.locator('#add-jav-subscription');
  const input=panel.locator('input').first();
  await input.waitFor();
  const suggestion=wait('/api/feeds/suggest');
  await input.fill('Lake Studio');
  const options=await (await suggestion).json();
  assert.deepEqual(options.items.map((r:{name:string})=>r.name),['Lake Studio']);
  const request=wait('/api/feeds/lookup');
  await input.press('Enter');
  const result=await(await request).json();
  assert.deepEqual(result.candidates.map((c:{id:string})=>c.id),['Lake1','Land8']);
  assert.deepEqual(result.suggested,['Lake1']);
  assert.deepEqual(result.dmm_candidates.map((row:{id:string})=>row.id),['71001']);
  const first=panel.locator('a[href="https://javdb.com/actors/Lake1"]').first();
  await first.waitFor();
  const dmm=panel.getByRole('row').filter({hasText:'71001'}).first();
  await dmm.waitFor();
  const jav=first.locator('xpath=ancestor::*[@role="row"]').first().locator('input[type="checkbox"]');
  assert.equal(await jav.isChecked(),true);
  const change=async (box: ReturnType<typeof panel.locator>)=>{
    const label=box.locator('xpath=ancestor::label').first();
    const target=await label.count()?label:box;
    await target.click();
    assert.equal(await box.isChecked(),true);
  };
  await change(dmm.locator('input[type="checkbox"]'));
  await page.screenshot({path:join(artifacts,'feed-selected.png')});
  const picked=await panel.getByRole('button',{name:/添加订阅/}).innerText();
  assert.equal(picked,'添加订阅（2）');
  const add=post();
  await panel.getByRole('button',{name:picked,exact:true}).click();
  const reply=await add;
  const sent=reply.request().postDataJSON();
  assert.deepEqual(sent.ids,['Lake1']);
  assert.deepEqual(sent.dmm_ids,['71001']);
  assert.deepEqual(sent.page_versions,{'javdb:Lake1':result.page_versions['javdb:Lake1'],
    'dmm:71001':result.page_versions['dmm:71001']});
  assert.equal(reply.status(),200);
  const profile=await reply.json();
  assert.equal(profile.created,true);
  assert.equal(profile.sources.length,2);
  const list=async()=> (await(await page.request.get(origin+'/api/feeds')).json()).sources;
  const before=await list();
  assert.equal(before.length,2);
  const toggle=page.getByRole('switch',{name:'启用 Lake Studio',exact:true}).first();
  await toggle.waitFor();
  const saved=post();
  const sw=toggle.locator('xpath=ancestor::label').first();
  await (await sw.count()?sw:toggle).click();
  const paused=await saved;
  assert.equal(paused.status(),200);
  const body=paused.request().postDataJSON();
  const after=await list();
  const held=after.find((row:{id:number})=>row.id===body.id);
  assert.equal(held.enabled,false);
  assert.equal(body.source_key,held.source_key);
  assert.equal(body.expected,true);
  const past=await page.request.post(origin+'/api/feeds/source',{headers:{Origin:origin},data:{
    action:'remove',id:held.id,source_key:held.source_key,expected:true,
  }});
  assert.equal(past.status(),409);
  await page.reload();
  await toggle.waitFor();
  await page.screenshot({path:join(artifacts,'feed-stopped.png')});
  const remove=page.getByRole('button',{name:'移除 Lake Studio',exact:true}).first();
  await remove.click();
  const dialog=page.locator('[data-confirm-modal]');
  await dialog.locator('[data-modal-cancel]').click();
  await dialog.waitFor({state:'detached'});
  assert.equal((await list()).length,2);
  await remove.click();
  const confirmed=post();
  const cleared=await holdUntilConfirmed(dialog.locator('[data-hold-confirm]'), confirmed);
  assert.equal(cleared.status(),200);
  const actual=cleared.request().postDataJSON();
  assert.equal(actual.source_key,held.source_key);
  assert.equal(actual.expected,false);
  assert.equal((await list()).length,1);
}

async function verifySubscriptions() {
  const origin = new URL(page.url()).origin;
  const post=(path:string)=>page.waitForResponse(r=>new URL(r.url()).pathname===path&&r.request().method()==='POST');
  const get=async(path:string)=>{
    const response=await page.request.get(origin+path);
    assert.equal(response.status(),200);
    return response.json();
  };
  const button=page.getByRole('button',{name:'拉取 Lake Editions',exact:true}).first();
  await button.waitFor();
  const manual=post('/api/feeds/check');
  await button.click();
  const response=await manual;
  const listed=await get('/api/feeds');
  const key=listed.sources.find((row:{id:number})=>row.id===1).source_key;
  assert.match(key,/^[0-9a-f]{64}$/);
  assert.deepEqual(response.request().postDataJSON(),{sources:[1],source_keys:{'1':key},background:true});
  const id=(await response.json()).job_id;
  const deadline=Date.now()+10000;
  let status=await get('/api/feeds/check');
  while ((status.job_id!==id||status.status==='running') && Date.now()<deadline) {
    await new Promise(resolve=>setTimeout(resolve,75));
    status=await get('/api/feeds/check');
  }
  assert.equal(status.status,'complete');
  assert.equal(status.checked,1);
  assert.equal(status.results[0].ok,true);
  assert.deepEqual(status.results[0].codes,['SSIS-950C','ABP-123A','TEST-700']);
  assert.equal(status.results[0].fresh,4);
  assert.equal(status.results[0].without_code,1);
  const row = page.getByRole('row').filter({has: page.getByRole('button',{name:'拉取 Lake Editions',exact:true})}).first();
  await row.getByText('3 条',{exact:true}).waitFor();
  assert.equal(await button.isEnabled(),true);
  await page.screenshot({path:join(artifacts,'feed-first.png')});
  await page.goto(origin+'/settings/subscriptions');
  const wrap=page.locator('#feedScheduleSetting');
  const input=wrap.locator('input[aria-label="订阅源拉取间隔"]');
  await input.waitFor();
  const saved=post('/api/feeds/schedule');
  await input.fill('480');
  await input.press('Enter');
  const interval=await(await saved).json();
  assert.equal(interval.enabled,true);
  assert.equal(interval.interval_minutes,480);
  const fire=await page.request.post(origin+'/api/feeds/schedule/run',{headers:{Origin:origin},data:{}});
  assert.equal(fire.status(),200);
  assert.equal((await fire.json()).running,true);
  const end=Date.now()+10000;
  let schedule=await get('/api/feeds/schedule');
  while(schedule.running&&Date.now()<end) {
    await new Promise(resolve=>setTimeout(resolve,75));
    schedule=await get('/api/feeds/schedule');
  }
  assert.equal(schedule.running,false);
  const auto=await get('/api/feeds/check');
  assert.equal(schedule.last_checked,2);
  assert.deepEqual(auto.results.map((r:{source:number;codes:string[]})=>[r.source,r.codes]),[
    [2,['092415_001','092415-001']], [3,['SSIS-950','MXDLP-343']]]);
  const entries=await get('/api/feeds/discoveries');
  assert.deepEqual(entries.items.map((x:{code:string})=>x.code).sort(),
    ['SSIS-950C','ABP-123A','TEST-700','092415_001','092415-001','SSIS-950','MXDLP-343'].sort());
  await wrap.evaluate(element=>element.scrollIntoView({block:'center',behavior:'instant'}));
  const [disabled] = await Promise.all([
    post('/api/feeds/schedule'), wrap.locator('[data-setting-switch]').click(),
  ]);
  const stop=await disabled.json();
  assert.equal(stop.enabled,false);
  assert.equal(stop.next_run_at,null);
  await wrap.getByRole('switch',{checked:false}).waitFor();
  await wrap.evaluate(element=>element.scrollIntoView({block:'center',behavior:'instant'}));
  await page.screenshot({path:join(artifacts,'feed-interval.png')});
}

async function verifySavedLink() {
  const origin=new URL(page.url()).origin;
  const button=page.locator('#stage [data-follow-detail-save]');
  await button.waitFor();
  assert.equal(await button.isEnabled(),true);
  const write=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/follow/save'&&response.request().method()==='POST');
  await button.click();
  const reply=await write;
  assert.equal(reply.status(),200);
  const token=reply.request().postDataJSON().entries['1'];
  assert.match(token,/^[0-9a-f]{64}$/);
  const body=await reply.json();
  assert.equal(body.item,1);
  assert.equal(body.asset_id,1);
  await page.locator('#stage [data-follow-detail-save][aria-label="已保存"]').waitFor();
  await page.reload();
  await button.waitFor();
  assert.equal(await button.getAttribute('aria-label'),'已保存');
  assert.equal(await button.isDisabled(),true);
  const stale=await page.request.post(origin+'/api/follow/save',{headers:{Origin:origin},
    data:{item:2,entries:{'2':token}}});
  assert.equal(stale.status(),409);
  const untouched=await(await page.request.get(origin+'/api/follow?item=2')).json();
  assert.equal(untouched.groups[0].primary.status,'seen');
  const entries={'1':token,'2':untouched.groups[0].primary.entry_key};
  assert.notEqual(entries['2'],token);
  await page.screenshot({path:join(artifacts,'linked-reload.png')});
  await page.goto(origin+'/follow');
  const later=page.locator('[data-follow-list] [data-follow-item="2"]');
  await later.waitFor();
  await later.hover();
  const fromList=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/save'&&r.request().method()==='POST');
  await later.locator('[data-follow-save="2"]').click();
  const listed=await fromList;
  assert.equal(listed.status(),200);
  assert.deepEqual(listed.request().postDataJSON(),{item:2,entries:{'2':entries['2']}});
  await page.locator('[data-follow-item="2"][data-status="saved"]').waitFor();
  assert.equal(await later.locator('[data-follow-save="2"]').isDisabled(),true);
  await page.screenshot({path:join(artifacts,'linked-list.png')});
  const all=await page.request.post(origin+'/api/follow/save',{headers:{Origin:origin},data:{items:[2,1,2],entries}});
  assert.equal(all.status(),200);
  const saved=await all.json();
  assert.deepEqual(saved.items,[2,1]);
  assert.deepEqual(saved.asset_ids,[1,1]);
  const summary=await(await page.request.get(origin+'/api/follow?summary=1')).json();
  assert.equal(summary.counts.saved,2);
  assert.equal(summary.counts.seen,0);
}

async function verifyFollowChecks() {
  const origin=new URL(page.url()).origin;
  const post=(url:string)=>page.waitForResponse(r=>new URL(r.url()).pathname===url&&r.request().method()==='POST');
  const get=async(url:string)=>{
    const response=await page.request.get(origin+url);
    assert.equal(response.status(),200);
    return response.json();
  };
  const first=page.locator('#follow-source-list').getByRole('button',{name:'检查 Lake Studio 的更新',exact:true}).first();
  await first.waitFor();
  const manual=post('/api/follow/check');
  await first.click();
  const started=await manual;
  const body=started.request().postDataJSON();
  const selected=(await get('/api/follow?summary=1')).sources.find((row:{id:number})=>row.id===1);
  assert.match(selected.source_key,/^[a-f0-9]{64}$/);
  assert.deepEqual(body,{sources:[1],source_keys:{'1':selected.source_key},background:true});
  const check=await started.json();
  const finish=async (job:string)=>{
    const deadline=Date.now()+10000;
    do {
      const info=await get('/api/follow/check');
      if (info.job_id===job && info.status==='complete') return info;
      if (info.job_id===job && info.status==='failed') throw new Error('source check did not complete');
      await new Promise(resolve=>setTimeout(resolve,80));
    }while(Date.now()<deadline);
    throw new Error('check failed to settle');
  };
  const answer=await finish(check.job_id);
  assert.equal(answer.checked,1);
  assert.deepEqual(answer.results.map((r:{source:number})=>r.source),[1]);
  await page.screenshot({path:join(artifacts,'follow-manual.png')});
  await page.goto(origin+'/settings/subscriptions');
  const wrap=page.locator('#followScheduleSetting');
  const minutes=wrap.locator('input[aria-label="自动检查间隔"]');
  await minutes.waitFor();
  const save=post('/api/follow/schedule');
  await minutes.fill('120');
  await minutes.press('Enter');
  const result=await(await save).json();
  assert.equal(result.enabled,true);
  assert.equal(result.interval_minutes,120);
  const run=await page.request.post(origin+'/api/follow/schedule/run',{headers:{Origin:origin},data:{}});
  assert.equal(run.status(),200);
  const scheduled=await run.json();
  assert.equal(scheduled.running,true);
  const deadline=Date.now()+10000;
  let latest=await get('/api/follow/schedule');
  while(latest.running && Date.now()<deadline){
    await new Promise(resolve=>setTimeout(resolve,80));
    latest=await get('/api/follow/schedule');
  }
  assert.equal(latest.running,false);
  assert.equal(latest.last_checked,1);
  assert.equal(latest.last_added,0);
  const automatic=await get('/api/follow/check');
  assert.notEqual(automatic.job_id,check.job_id);
  assert.deepEqual(automatic.results.map((r:{source:number})=>r.source),[2]);
  await page.screenshot({path:join(artifacts,'follow-schedule.png')});
  const off=post('/api/follow/schedule');
  await wrap.getByRole('switch').press('Space');
  const stopped=await(await off).json();
  assert.equal(stopped.enabled,false);
  assert.equal(stopped.next_run_at,null);
  const ignored=await page.request.post(origin+'/api/follow/schedule',{headers:{Origin:origin},data:{}});
  assert.equal(ignored.status(),200);
  assert.equal((await ignored.json()).enabled,false);
  const invalid=await page.request.post(origin+'/api/follow/check',{headers:{Origin:origin},data:{source:'1'}});
  assert.equal(invalid.status(),400);
  assert.equal((await get('/api/follow/check')).job_id,automatic.job_id);
  await page.reload();
  await wrap.getByRole('switch').waitFor();
  assert.equal((await get('/api/follow/schedule')).enabled,false);
}

async function verifySourceFields() {
  const origin=new URL(page.url()).origin;
  const panel=page.locator('[data-credential-provider="rule34xxx"]');
  await panel.waitFor();
  const fields=panel.locator('input[type="password"]');
  await fields.first().waitFor();
  assert.equal(await fields.count(),2);
  const review=async()=>{
    const reply=await page.request.get(origin+'/api/follow/credentials');
    assert.equal(reply.status(),200);
    const result=await reply.json();
    assert.equal(JSON.stringify(result).includes('NONFUNCTIONAL-UI'),false);
    return result.providers.find((p:{provider:string})=>p.provider==='rule34xxx');
  };
  const write=()=>page.waitForResponse(r=>r.request().method()==='POST'&&new URL(r.url()).pathname==='/api/follow/credential');
  const send=async(revision: string)=>{
    const wait=write();
    await panel.getByRole('button',{name:'保存配置',exact:true}).click();
    const reply=await wait;
    assert.equal(reply.status(),200);
    assert.equal(reply.request().postDataJSON().revision,revision);
    assert.equal((await reply.text()).includes('NONFUNCTIONAL-UI'),false);
    await page.waitForFunction(()=>Array.from(document.querySelectorAll<HTMLInputElement>('[data-credential-provider="rule34xxx"] input[type="password"]')).every(input=>!input.value));
    return review();
  };
  const initial = await review();
  assert.equal(initial.present,false);
  assert.match(initial.revision,/^[0-9a-f]{64}$/);
  await fields.nth(0).fill('NONFUNCTIONAL-UI-profile');
  await fields.nth(1).fill('NONFUNCTIONAL-UI-placeholder');
  const saved=await send(initial.revision);
  assert.deepEqual(saved.fields,['api_key','user_id']);
  assert.notEqual(saved.revision,initial.revision);
  assert.deepEqual(saved.missing,[]);
  await panel.getByRole('button',{name:'清除',exact:true}).waitFor();
  await fields.nth(1).fill('NONFUNCTIONAL-UI-updated');
  const ready=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/credentials'&&r.request().method()==='GET');
  const partial=await send(saved.revision);
  await ready;
  assert.deepEqual(partial.fields,['api_key','user_id']);
  assert.deepEqual(partial.missing,[]);
  assert.notEqual(partial.revision,saved.revision);
  const old=await page.request.post(origin+'/api/follow/credential',{headers:{Origin:origin},
    data:{provider:'rule34xxx',values:{},revision:saved.revision}});
  assert.equal(old.status(),409);
  assert.equal((await review()).revision,partial.revision);
  await page.screenshot({path:join(artifacts,'source-configured.png')});
  await panel.getByRole('button',{name:'清除',exact:true}).click();
  const ask=page.locator('[data-confirm-modal]');
  const confirm=ask.locator('[data-hold-confirm]');
  await confirm.waitFor();
  await ask.locator('[data-modal-cancel]').click();
  await ask.waitFor({state:'detached'});
  assert.equal((await review()).present,true);
  await panel.getByRole('button',{name:'清除',exact:true}).click();
  await confirm.waitFor();
  const clear=write();
  const cleared=await holdUntilConfirmed(confirm, clear);
  assert.equal(cleared.status(),200);
  assert.deepEqual(cleared.request().postDataJSON(),{provider:'rule34xxx',values:{},revision:partial.revision});
  await panel.getByRole('button',{name:'清除',exact:true}).waitFor({state:'detached'});
  assert.equal((await review()).present,false);
  await page.screenshot({path:join(artifacts,'source-revoked.png')});
}

async function verifyIntake() {
  const origin = new URL(page.url()).origin;
  const endpoint=origin+'/follow-manage?tab=add&source=a&source=b';
  for (const method of ['GET','HEAD']) {
    const response=await page.request.fetch(endpoint,{method,maxRedirects:0});
    assert.equal(response.status(),307);
    assert.equal(response.headers().location,'/subscriptions?tab=add&source=a&source=b');
    assert.match(response.headers()['cache-control']||'',/no-store/);
  }
  const input=page.getByRole('combobox',{name:'来源链接、名字或 id'});
  const url='https://simpcity.cr/threads/moonlight-art.4242/';
  await input.fill(url);
  const send=(path:string) => page.waitForResponse(r=>new URL(r.url()).pathname===path && r.request().method()==='POST');
  const pending=send('/api/follow/resolve');
  await input.press('Enter');
  assert.deepEqual((await pending).request().postDataJSON(),{lines:[url],background:true});
  const action=page.getByRole('button',{name:'添加选中（1）',exact:true});
  await action.waitFor();
  const read=async (path:string) => {
    const reply=await page.request.get(origin+path);
    assert.equal(reply.status(),200);
    return reply.json();
  };
  const job=await read('/api/follow/resolve');
  assert.equal(job.status,'complete');
  assert.equal(job.results[0].candidates[0].ref,'4242');
  assert.equal(job.results[0].candidates[0].known,false);
  assert.deepEqual((await read('/api/follow?summary=1')).sources,[]);
  await page.screenshot({path:join(artifacts,'follow-choice.png')});
  const added=send('/api/follow/source');
  const check=send('/api/follow/check');
  await action.click();
  const decision=await(await added).json();
  assert.equal(decision.provider,'simpcity');
  assert.equal(decision.checked.deferred,true);
  assert.deepEqual((await check).request().postDataJSON(),{sources:[decision.source],background:true});
  await action.waitFor({state:'hidden'});
  await page.goto(origin+'/subscriptions?tab=list');
  const toggle=page.locator('#follow-source-list').getByRole('switch',{name:/启用/}).first();
  await toggle.waitFor();
  const current = (await read('/api/follow?summary=1')).sources[0];
  assert.match(current.source_key, /^[0-9a-f]{64}$/);
  assert.equal(current.enabled, true);
  assert.equal((await read('/api/follow/resolve')).results[0].candidates[0].known,true);
  const disabled=send('/api/follow/source');
  await toggle.press('Space');
  const response=await disabled;
  assert.deepEqual(response.request().postDataJSON(),{action:'enabled',id:decision.source,enabled:false,
    source_key:current.source_key,expected:true});
  const result=await response.json();
  const late = await page.request.post(origin+'/api/follow/source',{headers:{Origin:origin},
    data:{action:'remove',id:decision.source,source_key:current.source_key,expected:true}});
  assert.equal(late.status(),409);
  assert.deepEqual(result,{ok:true,source:decision.source,enabled:false});
  await page.reload();
  await toggle.waitFor();
  assert.equal(await toggle.isChecked(),false);
  const state=(await read('/api/follow?summary=1')).sources;
  assert.equal(state.length,1);
  assert.equal(state[0].enabled,false);
  assert.equal(state[0].ref,'4242');
  assert.equal(state[0].last_checked_at,null);
  await page.screenshot({path:join(artifacts,'follow-disabled.png')});
  const created=await page.request.post(origin+'/api/follow/source',{headers:{Origin:origin},
    data:{action:'add',url:'https://simpcity.cr/threads/temporary-art.8181/',label:'Temporary Studio',defer_check:true}});
  assert.equal(created.status(),200);
  const extraId=(await created.json()).source;
  await page.reload();
  const remove=page.locator('#follow-source-list').getByRole('button',{name:'移除 Temporary Studio',exact:true}).first();
  await remove.click();
  const modal=page.locator('[data-confirm-modal]');
  await modal.locator('[data-modal-cancel]').click();
  await modal.waitFor({state:'detached'});
  const before=(await read('/api/follow?summary=1')).sources;
  assert.equal(before.length,2);
  const receipt=before.find((entry:{id:number})=>entry.id===extraId);
  await remove.click();
  const confirm=modal.locator('[data-hold-confirm]');
  await confirm.waitFor();
  const removing=send('/api/follow/source');
  const removed=await holdUntilConfirmed(confirm, removing);
  assert.equal(removed.status(),200);
  assert.deepEqual(removed.request().postDataJSON(),{action:'remove',id:extraId,
    source_key:receipt.source_key,expected:true});
  await remove.waitFor({state:'detached'});
  const retained=(await read('/api/follow?summary=1')).sources;
  assert.deepEqual(retained.map((row:{id:number})=>row.id),[decision.source]);
  assert.equal(retained[0].enabled,false);
}

async function verifyBind() {
  const check = page.getByRole('grid',{name:'已保存创作者别名',exact:true});
  await check.waitFor();
  assert.match(await check.innerText(),/Lunar Studio/);
  await page.getByRole('textbox',{name:'统一名称',exact:true}).fill('BlueLake');
  await page.getByRole('textbox',{name:'平台别名',exact:true}).fill('NorthLake');
  const added=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/author-alias'&&r.request().method()==='POST');
  await page.getByRole('button',{name:'保存别名',exact:true}).click();
  const result=await(await added).json();
  await check.getByText('NorthLake',{exact:true}).waitFor();
  assert.equal(result.author_aliases[0].canonical_name,'Lunar Studio');
  assert.deepEqual(result.author_aliases[0].aliases.map((row:{name:string})=>row.name),['BlueLake','NorthLake']);
  await page.screenshot({path:join(artifacts,'creator-alias.png')});
  const origin = new URL(page.url()).origin;
  await page.goto(origin+'/creators/Lunar%20Studio');
  const button=page.locator('[data-entity-held]').getByRole('button',{name:'是同一个人',exact:true});
  await button.waitFor();
  const registered=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/creator'&&r.request().method()==='POST');
  await button.click();
  const response=await registered;
  assert.match(response.request().postDataJSON().revision,/^[0-9a-f]{64}$/);
  const record=await response.json();
  assert.equal(record.bound,2);
  const repeated=await page.request.post(origin+'/api/follow/creator',{
    headers:{Origin:origin},data:response.request().postDataJSON(),
  });
  assert.equal(repeated.status(),409);
  await button.waitFor({state:'detached'});
  await page.reload();
  await page.getByText('Lunar Studio',{exact:true}).first().waitFor();
  assert.equal(await button.count(),0);
  await page.screenshot({path:join(artifacts,'creator-confirmed.png')});
}

async function verifyAuthor() {
  const card=page.locator('#index [data-follow-author="name:lunarstudio"]');
  await card.waitFor();
  const origin=new URL(page.url()).origin;
  const names=await (await page.request.get(origin+'/api/follow/authors')).json();
  const avatar=names.items[0].avatar;
  assert.equal(avatar,'/follow-avatar?service=fanbox&id=creator0');
  const portrait=await page.request.get(origin+avatar);
  const info=await page.request.head(origin+avatar);
  assert.equal(portrait.status(),200);
  assert.equal(info.status(),200);
  for (const extra of ['&id=creator0', '&provider=kemono&ref=fanbox%2F123', '&service=fanbox']) {
    assert.equal((await page.request.get(origin+avatar+extra)).status(),404);
    assert.equal((await page.request.head(origin+avatar+extra)).status(),404);
  }
  assert.equal(Number(info.headers()['content-length']),(await portrait.body()).length);
  const suggest=await(await page.request.get(origin+'/api/follow/suggest?q=Blue')).json();
  assert.equal(suggest.groups[0].items[0].value,'BlueLake');
  const field=page.locator('#index [data-index-search] input').first();
  await field.waitFor();
  const query=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/authors'&&new URL(r.url()).searchParams.get('q')==='BlueLake');
  await field.fill('BlueLake');
  const reply=await (await query).json();
  assert.equal(reply.total,1);
  assert.equal(reply.items[0].k,'Lunar Studio');
  assert.equal(reply.items[0].n,8);
  assert.equal('_names' in reply.items[0],false);
  await card.waitFor();
  await page.screenshot({path:join(artifacts,'author-name.png')});
  const tags=await (await page.request.get(new URL('/api/follow/tags?types=all&q=Ｆｏｒｅｓｔ',page.url()).href)).json();
  assert.deepEqual(tags.items.map((v:{k:string;n:number})=>[v.k,v.n]),[['Forest',8]]);
  await card.click();
  await page.locator('[data-follow-list] [data-follow-item]').first().waitFor();
  assert.equal(new URL(page.url()).searchParams.get('author'),'name:lunarstudio');
  await page.goto(origin+'/posts/1');
  await page.locator('#stage [data-follow-tags-edit]').click();
  await page.locator('#stage [data-tag-plus]').click();
  const picker=page.locator('#stage [data-tag-picker]');
  await picker.locator('input').fill('晨光');
  const update=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/tag'&&r.request().method()==='POST');
  await picker.locator('[data-pick="晨光"]').click();
  const write=await update;
  const answer=await write.json();
  assert.match(answer.item.entry_key,/^[a-f0-9]{64}$/);
  assert.equal(write.request().postDataJSON().entry_key,answer.item.entry_key);
  assert.deepEqual(answer.item.custom_tags,['晨光']);
  await page.locator('#stage [data-follow-tag-editor]').getByText('晨光',{exact:true}).first().waitFor();
  await page.screenshot({path:join(artifacts,'author-tag.png')});
  await page.reload();
  await page.locator('#stage [data-follow-tag-editor]').getByText('晨光',{exact:true}).first().waitFor();
}

async function verifyHistory() {
  const cards = page.locator('[data-follow-list] > [data-follow-item]');
  await cards.first().waitFor();
  const first = cards.first();
  const request=async (path:string) => page.evaluate(async path => {
    const result = await fetch(path);
    if(!result.ok) throw Error('follow response '+result.status);
    return result.json();
  },path);
  const ids = [];
  const primary = (await request('/api/follow?item=53')).groups[0].primary;
  assert.match(primary.entry_key, /^[0-9a-f]{64}$/);
  const entries = { '53': primary.entry_key };
  for(const offset of [0,24,48]){
    const data = await request('/api/follow?limit=24&offset='+offset);
    assert.equal(data.has_more, offset!==48);
    assert.equal(data.counts.new,53);
    ids.push(...data.groups.map((g:{primary:{id:number}})=>g.primary.id));
  }
  assert.deepEqual(ids, Array.from({length:53},(_,i)=>53-i));
  await page.screenshot({path:join(artifacts,'posts-all.png')});
  assert.equal(await first.getAttribute('data-follow-item'),'53');
  await first.hover();
  const changed=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/status'&&r.request().method()==='POST');
  await first.getByRole('button',{name:'标记已看'}).click();
  const mark=await changed;
  assert.deepEqual(mark.request().postDataJSON(),{item:53,to:'seen',expected:'new',entries});
  const answer=await mark.json();
  assert.deepEqual(answer.previous,{'53':'new'});
  await page.locator('[data-follow-item="53"][data-status="seen"]').waitFor();
  const undo=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/status'&&r.request().method()==='POST');
  await page.locator('#toasts').getByRole('button',{name:'撤销'}).click();
  const reverted = await undo;
  assert.deepEqual(reverted.request().postDataJSON(),{item:53,to:'new',expected:'seen',entries});
  const reversed=await reverted.json();
  assert.deepEqual(reversed.previous,{'53':'seen'});
  await page.locator('[data-follow-item="53"][data-status="new"]').waitFor();
  const hot=await request('/api/follow?sort=hot&limit=24');
  const related=await request('/api/follow?source=1&limit=24');
  assert.equal(related.counts.new,27);
  assert.ok(related.groups.every((g:{primary:{source_id:number}})=>g.primary.source_id===1));
  assert.deepEqual(hot.groups.slice(0,4).map((g:{primary:{id:number}})=>g.primary.id), [48,37,27,16]);
  await first.hover();
  await first.getByRole('button',{name:/打开 .* 详情/}).click();
  await page.waitForURL('**/posts/53');
  const seen=page.locator('#stage [data-follow-detail-status="seen"]');
  await seen.waitFor();
  const write=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/follow/status'&&r.request().method()==='POST');
  await seen.click();
  assert.deepEqual((await write).request().postDataJSON(),{item:53,to:'seen',expected:'new',entries});
  await page.locator('#stage [data-follow-detail-status="seen"][aria-pressed="true"]').waitFor();
  await page.screenshot({path:join(artifacts,'post-seen.png')});
  const origin=new URL(page.url()).origin;
  const late=await page.request.post(origin+'/api/follow/status',{
    headers:{Origin:origin},data:{item:53,to:'ignored',expected:'new',entries},
  });
  assert.equal(late.status(),409);
  const data=await request('/api/follow?item=53');
  assert.equal(data.groups[0].primary.status,'seen');
}

async function verifyDetail() {
  const title = page.locator('[data-jav-info] h1');
  await title.waitFor();
  assert.equal((await title.innerText()).trim(),'259LUXU-891 湖畔纪行');
  await page.evaluate(() => {
    const result = {ok:true, page:1, more:false, items:[{id:'old',content:'旧作品的短评',username:'样本',created_at:'2026-12-01'}]};
    localStorage.setItem('peach.jav-reviews.v2', JSON.stringify([{code:'259LUXU-891',saved:Date.now(),result}]));
  });
  await page.reload();
  await title.waitFor();
  const toggle = page.locator('[data-jav-reviews] summary');
  const request = page.waitForResponse(r => new URL(r.url()).pathname === '/api/jav/reviews');
  await toggle.click();
  const response = await request;
  assert.equal(response.status(), 200);
  const reviews = page.locator('[data-jav-review]');
  await reviews.nth(1).waitFor();
  assert.equal(new URL(response.url()).searchParams.get('source_id'), 'Sample1');
  assert.ok((await reviews.first().innerText()).includes('匿名用户'));
  assert.ok((await reviews.nth(1).innerText()).includes('样本评论 1'));
  assert.equal(await page.getByText('旧作品的短评').count(),0);
  await page.screenshot({path:join(artifacts,'work-reviews.png')});
  await page.reload();
  await title.waitFor();
  await toggle.click();
  await reviews.nth(1).waitFor();
  assert.equal(await reviews.count(), 2);
  await page.screenshot({path:join(artifacts,'work-reload.png')});
}

async function verifyCatalog() {
  const mode = page.locator('[data-filter-row="bottom"] label:has(input[value="list"])');
  await mode.click();
  const items = page.locator('[data-online-catalog-table] [data-release-row]');
  await items.first().waitFor();
  assert.equal(await items.count(), 3);
  const data = await (await page.request.get(new URL('/api/jav/catalog?page=1', page.url()).href)).json();
  assert.equal(data.items[2].id, 'pchx00703');
  assert.equal(data.items[2].code, '');
  assert.equal(data.items[2].duration, null);
  assert.deepEqual(data.items[2].tags, []);
  assert.equal(await items.filter({hasText:'PCHX-799'}).count(), 0);
  assert.equal(await items.filter({hasText:'错位标签'}).count(), 0);
  assert.equal(data.total, 3);
  assert.equal(data.items[0].code, 'PCHX-701');
  assert.equal(data.items[1].code, 'MXDLP-0343');
  const search=page.getByRole('searchbox',{name:'筛选本页',exact:true});
  await search.fill('MXDLP-0343');
  await items.filter({hasText:'PCHX-701'}).first().waitFor({state:'detached'});
  assert.equal(await items.count(), 1);
  await page.screenshot({path:join(artifacts,'dmm-filter.png')});
  await search.fill('');
  await items.filter({hasText:'PCHX-701'}).first().waitFor();
  await page.screenshot({path:join(artifacts,'dmm-all.png')});
}

async function verifyDiscovery() {
  const cards = page.getByRole('region', {name:'为你推荐', exact:true}).locator('article');
  await cards.first().waitFor();
  const progress = new URL('/api/jav/discoveries/metadata', page.url()).href;
  const until = Date.now() + 16000;
  for (;;) {
    const state = (await (await page.request.get(progress)).json()).metadata_job;
    if (state?.status === 'complete' && state.completed === 3) break;
    assert.ok(Date.now() < until, JSON.stringify(state));
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  await page.reload();
  await cards.nth(2).waitFor();
  const read = async (scope:string, sort='taste') => {
    const url = new URL('/api/jav/discoveries', page.url());
    url.searchParams.set('scope', scope);
    url.searchParams.set('sort', sort);
    return (await page.request.get(url.href)).json();
  };
  const external = await read('external');
  assert.equal(external.metadata_coverage,3);
  assert.equal(external.ranking_method,'mmr');
  assert.deepEqual(external.items.map((x: {code:string})=>x.code), ['PCHX-701','FC2-PPV-3701252','259LUXU-891']);
  assert.deepEqual(external.items.map((x: {rank:number})=>x.rank), [1,2,3]);
  assert.ok(external.items[0].score > external.items[1].score);
  assert.ok(external.items.every((x: {reason_codes:string[]})=>x.reason_codes.length));
  const local = await read('library');
  assert.equal(local.items.length, 1);
  assert.equal(local.items[0].code, 'PCHX-880');
  assert.equal(local.items[0].asset_id, 1);
  await page.screenshot({path:join(artifacts,'discovery-remote.png')});
  const score = page.getByRole('button',{name:'按来源评分排序',exact:true});
  const sorted = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/api/jav/discoveries' && url.searchParams.get('sort') === 'source_score';
  });
  await score.click();
  await page.getByRole('radio', {name:'降序', exact:true}).click();
  const byScore = await (await sorted).json();
  assert.equal(byScore.ranking_method, 'field-sort');
  assert.deepEqual(byScore.items.map((x:{source_score:number})=>x.source_score),[5,4,3]);
  await cards.first().getByRole('heading',{name:/FC2-PPV-3701252/}).waitFor();
  await page.getByRole('radio',{name:'馆藏探索',exact:true}).click();
  await page.getByRole('heading',{name:/PCHX-880/}).waitFor();
  assert.equal(await cards.count(),1);
  await page.screenshot({path:join(artifacts,'discovery-local.png')});
  await page.getByRole('radio',{name:'库外发现',exact:true}).click();
  await cards.nth(2).waitFor();
}

async function verifyReleases() {
  const cards = page.locator('[data-jav-title]');
  await cards.first().waitFor();
  const progress = new URL('/api/jav/discoveries/metadata', page.url()).href;
  const until = Date.now() + 16000;
  for (;;) {
    const state = (await (await page.request.get(progress)).json()).metadata_job;
    if (state?.status === 'complete' && state.completed === 3) break;
    assert.ok(Date.now() < until, JSON.stringify(state));
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  await page.reload();
  await cards.first().waitFor();
  const listing = await (await page.request.get(new URL('/api/jav/releases', page.url()).href)).json();
  assert.deepEqual(await cards.allTextContents(), ['PCHX-701 远山纪行', '259LUXU-891 湖畔纪行', 'FC2-PPV-3701252 星空纪行']);
  assert.equal(listing.total, 3);
  assert.equal(listing.metadata_unread, 0);
  assert.equal(listing.metadata_job.completed, 3);
  assert.equal(listing.metadata_job.failed, 0);
  assert.deepEqual(listing.items.map((x: {source_score:number}) => x.source_score), [3, 4, 5]);
  assert.deepEqual(listing.items.map((x: {duration:number}) => x.duration), [5880, 5940, 6000]);
  await page.screenshot({path:join(artifacts,'release-ready.png')});
  await page.locator('[data-release-tiers]').getByRole('button',{name:'午后 1',exact:true}).click();
  const filtered = page.locator('[data-catalog-readout]').filter({hasText:/1.*3/});
  await filtered.first().waitFor();
  assert.deepEqual(await cards.allTextContents(), ['259LUXU-891 湖畔纪行']);
  await page.screenshot({path:join(artifacts,'release-filtered.png')});
  await page.getByRole('button',{name:'清除筛选',exact:true}).first().click();
  await cards.nth(2).waitFor();
}

async function verifyWants() {
  const form = page.getByRole('textbox', { name: '番号', exact: true });
  const saved = () => page.waitForResponse(r => new URL(r.url()).pathname === '/api/wants' && r.request().method() === 'POST');
  for (const fresh of [true, false]) {
    await form.fill(fresh ? 'PCHX-701-CD1.mp4' : 'pchx701');
    const response = saved();
    await form.press('Enter');
    const sent = await response;
    assert.equal(sent.status(), 200, await sent.text());
    const answer = await sent.json();
    assert.equal(answer.created, fresh);
    assert.equal(answer.want.code, 'PCHX-701');
    assert.equal(answer.want.phase, 'unreleased');
    assert.equal(answer.want.title, '远山记录');
  }
  const row = page.locator('[data-want-id]').filter({ hasText: 'PCHX-701' });
  await row.waitFor();
  await page.reload();
  await row.waitFor();
  assert.equal(await row.count(), 1);
  await page.screenshot({path:join(artifacts,'want-row.png')});
  await page.locator('#selectMode').click();
  await row.getByRole('checkbox').press('Space');
  const dock = page.getByLabel('所选想要的操作', { exact: true });
  await dock.getByRole('button', {name: '移除', exact:true}).click();
  const dialog = page.locator('[data-confirm-modal]');
  const removed = saved();
  await dialog.locator('[data-modal-confirm]').click();
  const removal = await removed;
  assert.equal(removal.request().postDataJSON().expected[0].code, 'PCHX-701');
  assert.equal((await removal.json()).affected, 1);
  await row.waitFor({state:'detached'});
  const restored = saved();
  await page.getByRole('button', { name: '撤销', exact: true }).last().click();
  assert.equal((await (await restored).json()).affected, 1);
  await row.waitFor();
  await page.reload();
  await row.waitFor();
  assert.equal(await row.count(), 1);
  await page.screenshot({path:join(artifacts,'want-restored.png')});
  const unavailable = await page.request.get(new URL('/api/wants/magnets?id=1', page.url()).href);
  assert.equal((await unavailable.json()).state, 'unavailable');
  const ready = page.waitForResponse(r => new URL(r.url()).pathname === '/api/wants/magnets'
    && new URL(r.url()).searchParams.get('id') === '2');
  await form.fill('PCHX-703');
  const adding = saved();
  await form.press('Enter');
  assert.equal((await (await adding).json()).want.phase, 'searching');
  const pending = page.locator('[data-want-id="2"] [data-want-magnets]');
  await pending.scrollIntoViewIfNeeded();
  const resources = await (await ready).json();
  assert.equal(resources.state, 'ready');
  assert.equal(resources.complete, true);
  assert.deepEqual(resources.items, []);
  await page.screenshot({path:join(artifacts,'want-resources.png')});
}

async function upgradeControls() {
  const section = page.locator('#upgradeRepairs');
  await section.waitFor();
  const start = section.getByRole('button', { name: '开始更新', exact: true });
  await start.waitFor({ timeout: 10000 });
  const retry = section.getByRole('button', { name: '重试失败项', exact: true });
  const restarted = page.waitForResponse(r => r.request().method() === 'POST'
    && new URL(r.url()).pathname === '/api/configuration/upgrade-repairs/retry');
  await retry.click();
  const reply = await restarted;
  assert.equal(reply.status(), 200, await reply.text());
  const reset = await reply.json();
  assert.equal(reset.enabled, false);
  assert.ok(reset.items.every((item: { failed?: number }) => !item.failed));
  const apply = async (button: string, action: string) => {
    const command = page.waitForResponse(r => r.request().method() === 'POST'
      && new URL(r.url()).pathname === '/api/configuration/upgrade-repairs');
    await section.getByRole('button', { name: button, exact: true }).click();
    const response = await command;
    assert.equal(response.status(), 200, await response.text());
    assert.equal(response.request().postDataJSON().action, action);
    const body = await response.json();
    assert.equal(body.available, true);
    assert.equal(body.started, true);
    assert.equal(body.enabled, action === 'start');
    assert.ok(Array.isArray(body.items));
  };
  await apply('开始更新', 'start');
  await apply('停止派发', 'pause');
  await page.reload();
  await section.getByRole('button', {name: '继续更新', exact: true}).waitFor();
  await section.screenshot({path:join(artifacts,'upgrade-paused.png')});
  const report = await page.request.get(new URL('/api/configuration/upgrade-repairs/review', page.url()).href);
  assert.equal(report.status(), 200);
  assert.match(report.headers()['content-disposition'], /upgrade-review\.json/);
  assert.deepEqual((await report.json()).codes, []);
  await apply('继续更新', 'start');
  await apply('停止派发', 'pause');
}

async function checkResources() {
  const panel = page.locator('#resource-sync');
  const applyUrl = '/api/resource-sync/apply';
  const scanUrl = '/api/resource-sync/scan';
  const submitted: string[] = [];
  page.on('request', req => {
    if (new URL(req.url()).pathname === applyUrl && req.method() === 'POST') submitted.push(req.postDataJSON().scan_id);
  });
  const scan = page.waitForResponse(async r => new URL(r.url()).pathname === scanUrl
    && r.ok() && (await r.json()).status === 'complete');
  await panel.locator('[data-resource-scan]').click();
  const preview = await (await scan).json();
  assert.ok(preview.scan_id);
  assert.equal(preview.missing, 0);
  assert.equal(preview.empty, 1);
  assert.equal(preview.unreadable, 0);
  assert.equal(preview.cache.files, 0);
  assert.equal(preview.applied, false);
  assert.deepEqual(preview.sources.map((s: { location: string }) => s.location), ['local']);
  assert.doesNotMatch(JSON.stringify(preview), /empty-resource-fixture|fourthmovie|empty_dirs|vanished_ids/);
  const clean = panel.getByRole('button', { name: '清理失效条目', exact: true });
  await clean.click();
  const dialog = page.locator('[data-confirm-modal]');
  await dialog.locator('[data-modal-cancel]').click();
  await dialog.waitFor({ state: 'detached' });
  assert.deepEqual(submitted, []);
  await clean.click();
  const confirm = dialog.locator('[data-hold-confirm]');
  await confirm.waitFor();
  await page.screenshot({ path: join(artifacts, 'resource-confirm.png') });
  const started = page.waitForResponse(r => new URL(r.url()).pathname === applyUrl && r.request().method() === 'POST');
  const complete = page.waitForResponse(async r => new URL(r.url()).pathname === applyUrl
    && r.ok() && (await r.json()).status === 'complete');
  const post = await holdUntilConfirmed(confirm, started);
  assert.equal(post.status(), 200, await post.text());
  assert.equal(post.request().postDataJSON().confirm, true);
  const done = await (await complete).json();
  assert.equal(done.dirs_removed, 1);
  assert.equal(done.purged, 0);
  assert.equal(done.vanished, 0);
  assert.equal(done.cache_removed, 0);
  assert.equal(done.blocked_count, 0);
  assert.deepEqual(submitted, [preview.scan_id]);
  await panel.getByText(/已永久删除 0 条/).first().waitFor();
  await page.reload();
  await panel.getByText(/已永久删除 0 条/).first().waitFor();
  await page.screenshot({ path: join(artifacts, 'resource-receipt.png') });
}

async function sharePreview() {
  const editor = page.locator('[data-profile-editor="performer"]');
  await page.locator('[data-entity-title] [data-profile-edit-open]').click();
  const planned = page.waitForResponse(r => new URL(r.url()).pathname === '/api/configuration/seed-sharing/name');
  await editor.getByRole('button', { name: '贡献中文名', exact: true }).click();
  const plan = await planned;
  assert.equal(plan.status(), 200);
  assert.equal(plan.headers()['cache-control'], 'no-store');
  const identity = await plan.json();
  assert.equal(identity.eligible, true);
  assert.deepEqual(identity.original_names, ['テスト']);
  assert.deepEqual(identity.refs, [{ provider: 'example', kind: 'actress', id: 'sample73' }]);
  const dialog = page.locator('[data-name-contribution-dialog]');
  await dialog.getByRole('textbox', { name: /中文名/ }).fill('测试译名');
  const saved = page.waitForResponse(r => new URL(r.url()).pathname === '/api/configuration/seed-sharing/name'
    && r.request().method() === 'POST');
  await dialog.getByRole('button', { name: '提交候选' }).click();
  const result = await saved;
  assert.equal(result.status(), 200, await result.text());
  assert.equal((await result.json()).status, 'candidate');
  await dialog.waitFor({ state: 'detached' });
  const changes: string[] = [];
  page.on('request', req => {
    if (req.method() === 'POST' && new URL(req.url()).pathname.endsWith('-sharing')) changes.push(new URL(req.url()).pathname);
  });
  const stateReady = page.waitForResponse(r => new URL(r.url()).pathname === '/api/configuration/community-sharing');
  await page.goto(new URL('/settings/library?section=' + encodeURIComponent('应用与维护'), page.url()).href);
  const state = await (await stateReady).json();
  assert.equal(state.metadata.name_candidates.pending, 1);
  for (const component of [state.library, state.metadata, state.product_usage]) assert.equal(component.enabled, false);
  const region = page.getByRole('region', { name: 'Peach 共建计划', exact: true });
  const previewReady = page.waitForResponse(r => new URL(r.url()).pathname === '/api/configuration/seed-sharing/preview');
  await region.getByRole('button', { name: '预览分享内容', exact: true }).click();
  const preview = await previewReady;
  assert.equal(preview.status(), 200, await preview.text());
  assert.equal(preview.headers()['cache-control'], 'no-store');
  const payload = (await preview.json()).data;
  const names = payload.claims.filter((c: {field: string}) => c.field === 'chinese-name');
  assert.equal(names.length, 1);
  assert.equal(names[0].value, '测试译名');
  assert.doesNotMatch(JSON.stringify(payload), /local73|fourthmovie|Sample Performer/);
  const details = region.getByRole('region', { name: '分享内容预览', exact: true });
  await details.getByText('分享范围与数据明细', { exact: true }).click();
  await details.getByText(/测试译名/).first().waitFor();
  await region.scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(artifacts, 'share-preview.png') });
  await region.getByRole('button', { name: '取消', exact: true }).click();
  await details.waitFor({ state: 'detached' });
  await page.reload();
  const toggle = region.getByRole('switch', { name: '发送可选遥测', exact: true });
  await toggle.waitFor();
  assert.equal(await toggle.isChecked(), false);
  assert.deepEqual(changes, []);
}

async function reviewCreator() {
  const first = page.locator('[data-review-key="first"]');
  const submit = async (label: string, status: string) => {
    const saved = page.waitForResponse(r =>
      new URL(r.url()).pathname === '/api/review/decision' && r.request().method() === 'POST');
    await first.getByRole('button', { name: label, exact: true }).click();
    const response = await saved;
    assert.equal(response.status(), 200, await response.text());
    assert.equal(response.request().postDataJSON().status, status);
    const result = await response.json();
    assert.equal(result.item_key, 'first');
    assert.equal(result.category, 'creator_tags');
    assert.equal(result.applied_assets, status === 'approved' ? 1 : 0);
    await first.waitFor({ state: 'detached' });
  };
  await first.waitFor();
  assert.equal(await first.count(), 1);
  assert.match(await first.innerText(), /Sample Artist/);
  await page.screenshot({ path: join(artifacts, action + '.png') });
  if (action === 'review-later') {
    await submit('稍后处理', 'skipped');
    await page.reload();
    await page.locator('[data-review-key="second"]').waitFor();
    assert.equal(await first.count(), 0);
  } else {
    await submit('恢复待处理', 'restore');
    await page.goto(new URL('/review?category=creator_tags', page.url()).href);
    await submit('通过', 'approved');
    await page.reload();
    await page.locator('[data-review-key="second"]').waitFor();
    assert.equal(await first.count(), 0);
    await page.screenshot({ path: join(artifacts, 'review-complete.png') });
  }
}

async function browseDuringScan() {
  const run = requiredEnv('PEACH_E2E_SCAN_ID');
  await page.setViewportSize({ width: 1120, height: 465 });
  const toggle = page.locator('#toasts [data-processing-toggle]');
  await toggle.waitFor();
  const search = page.locator('#q');
  const result = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/api/items' && url.searchParams.get('q') === 'fourthmovie'
      && url.searchParams.has('offset');
  });
  await search.fill('fourthmovie');
  await search.press('Enter');
  assert.deepEqual((await (await result).json()).items.map((item: { id: number }) => item.id), [1]);
  await page.locator('#grid [data-media-card][data-id="1"]').waitFor();
  const session = await page.context().newCDPSession(page);
  try {
    await session.send('Emulation.setPageScaleFactor', { pageScaleFactor: 1.1 });
    await page.evaluate(() => window.scrollTo(0, 120));
    await page.waitForFunction(() => scrollY > 0 && (visualViewport?.scale ?? 0) > 1);
    const state = () => page.evaluate(() => ({ top: scrollY, scale: visualViewport?.scale, query: location.search }));
    const before = await state();
    assert.equal(new URLSearchParams(before.query).get('q'), 'fourthmovie');
    const initial = await toggle.getAttribute('aria-expanded');
    for (const expanded of [initial === 'false', initial === 'true']) {
      await toggle.click();
      assert.equal(await toggle.getAttribute('aria-expanded'), String(expanded));
      assert.deepEqual(await state(), before);
      assert.equal(await search.inputValue(), 'fourthmovie');
    }
    const reply = await page.request.get(requiredEnv('PEACH_E2E_ORIGIN') + '/api/tasks/' + run);
    assert.equal((await reply.json()).run.control.state, 'paused');
    await page.screenshot({ path: join(artifacts, 'browse-scanning.png') });
  } finally {
    await session.detach();
  }
}

async function cropAndRestore() {
  await page.goto(new URL('/assets/1', page.url()).href);
  const edit = page.locator('[data-cover-crop]');
  const modal = page.locator('[data-modal-kind="cover-crop"]');
  const frame = modal.locator('[data-crop-box]');
  const position = () => frame.evaluate(node => node.getBoundingClientRect().left);
  const submit = async (name: string) => {
    const result = page.waitForResponse(response => new URL(response.url()).pathname === '/api/cover-crop'
      && response.request().method() === 'POST');
    await modal.getByRole('button', { name, exact: true }).click();
    const response = await result;
    assert.equal(response.status(), 200, await response.text());
    await modal.waitFor({ state: 'detached' });
    return { input: response.request().postDataJSON(), saved: await response.json() };
  };
  await edit.click({ timeout: 15_000 });
  const left = await position();
  await frame.press('ArrowLeft');
  assert.ok(await position() < left);
  await page.screenshot({ path: join(artifacts, 'crop.png') });
  const manual = await submit('用这一块');
  assert.equal(manual.saved.poster_box.method, 'manual');
  assert.deepEqual(manual.saved.poster_box.px, [2200, 1485]);
  assert.equal(manual.saved.poster_box.x0, manual.input.box.x0);
  await page.reload();
  await edit.click();
  assert.ok(await position() < left);
  const restored = await submit('恢复默认');
  assert.equal(restored.input.box, null);
  assert.notEqual(restored.saved.poster_box?.method, 'manual');
}

async function portraits() {
  await page.goto(new URL('/performers', page.url()).href);
  const face = page.locator('img[src^="/entity-image?kind=performer"]').first();
  await face.waitFor({ timeout: 15_000 });
  const indexed = new URL(await face.evaluate((img: HTMLImageElement) => img.src));
  assert.equal(indexed.searchParams.get('thumb'), '1');
  assert.ok(indexed.searchParams.get('v'));
  assert.equal(await width(face), 640);
  await page.screenshot({ path: join(artifacts, 'people.png') });
  for (const [section, kind, title] of [
    ['performers', 'performer', 'Mira Demo'], ['creators', 'creator', 'Sample Author'],
    ['series', 'series', 'Sample Edition'], ['agencies', 'agency', 'Demo Office'],
    ['studios', 'studio', 'North Sample'],
  ] as const) {
    await page.goto(new URL(`/${section}/${encodeURIComponent(title)}`, page.url()).href);
    const image = page.locator(`[data-entity-portrait][data-entity-kind="${kind}"] img`).first();
    await image.waitFor({ timeout: 15_000 });
    const url = new URL(await image.evaluate((img: HTMLImageElement) => img.src));
    if (kind === 'studio') {
      assert.equal(url.pathname, '/logo');
      assert.equal(url.searchParams.get('variant'), 'large');
      assert.equal(await width(image), 330);
    } else {
      assert.equal(url.pathname, '/entity-image');
      assert.equal(url.searchParams.get('kind'), kind);
      assert.ok(!url.searchParams.has('thumb'));
      assert.equal(await width(image), 920);
    }
    if (kind === 'performer') {
      assert.equal(url.searchParams.get('v'), indexed.searchParams.get('v'));
      assert.equal(url.searchParams.get('id'), indexed.searchParams.get('id'));
    }
    const headers = await page.request.head(url.href);
    assert.equal(headers.status(), 200);
    assert.equal(headers.headers()['content-type'], 'image/png');
    assert.ok(headers.headers().etag);
    await page.screenshot({ path: join(artifacts, `${kind}.png`) });
  }
  const target = (kind: string) => page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/api/entity' && url.searchParams.get('kind') === kind && response.ok();
  });
  const work = page.locator('[data-entity-grid] [data-media-card][data-id="1"]').first();
  const person = target('performer');
  await page.goto(new URL('/performers/' + encodeURIComponent('小米'), page.url()).href);
  const profile = await (await person).json();
  assert.equal(profile.canonical_name, 'Mira Demo');
  assert.equal(profile.asset_count, 1);
  assert.equal(profile.agency.canonical_name, 'Demo Office');
  assert.deepEqual(profile.tags.map((t: { k: string }) => t.k), ['合成场景']);
  await work.waitFor();
  await page.screenshot({ path: join(artifacts, 'index-alias.png') });
  const agency = target('agency');
  await page.locator('[data-entity-card] [data-agency="Demo Office"]').click();
  const company = await (await agency).json();
  assert.equal(company.member_count, 1);
  assert.equal(company.related_performers[0].id, profile.id);
  assert.equal(company.asset_count, 1);
  const member = page.locator('#index [data-k="Mira Demo"]').first();
  await member.waitFor();
  await page.screenshot({ path: join(artifacts, 'index-agency.png') });
  await member.click();
  await page.locator('[data-entity-portrait][data-entity-kind="performer"]').waitFor();
  await work.waitFor();
  const tag = target('tag');
  await page.goto(new URL('/tags/' + encodeURIComponent('合成场景'), page.url()).href);
  assert.equal((await (await tag).json()).asset_count, 1);
  await work.waitFor();
  assert.equal(await page.locator('[data-entity-grid] [data-media-card]').count(), 1);
  await page.screenshot({ path: join(artifacts, 'index-tag.png') });
}

async function pictures() {
  const cover = page.locator('#grid [data-media-card] img[src^="/cover?"]').first();
  await cover.waitFor({ timeout: 15_000 });
  const source = new URL(await cover.evaluate((img: HTMLImageElement) => img.src));
  assert.equal(source.searchParams.get('code'), 'SYN-281');
  const tier = source.searchParams.get('thumb');
  assert.ok(tier === '2' || tier === '1');
  assert.equal(await width(cover), tier === '2' ? 800 : 1600);
  await page.screenshot({ path: join(artifacts, 'cover.png') });
  const headers = await page.request.head(source.href);
  assert.equal(headers.status(), 200);
  assert.equal(headers.headers()['content-type'], 'image/webp');
  assert.equal(headers.headers()['cache-control'], 'private, no-cache');
  const etag = headers.headers().etag;
  assert.ok(etag);
  assert.equal((await page.request.get(source.href, { headers: { 'If-None-Match': etag } })).status(), 304);
  await cropAndRestore();
  await page.goto(new URL('/performers/Studio%20Sample?media=photos', page.url()).href);
  const cells = page.locator('[data-photo-cell] img[src^="/photo-thumb?"]');
  await cells.nth(1).waitFor({ timeout: 15_000 });
  assert.equal(await cells.count(), 2);
  assert.equal(await width(cells.first()), 640);
  assert.equal(await width(cells.nth(1)), 640);
  await page.screenshot({ path: join(artifacts, 'photos.png') });
  await cells.first().click();
  const box = page.locator('dialog[data-photo-lightbox][open]');
  const main = box.locator('[data-photo-main] .swiper-slide-active img');
  await main.waitFor();
  assert.equal(await width(main), 960);
  assert.equal(new URL(await main.evaluate((img: HTMLImageElement) => img.src)).pathname, '/photo');
  await box.locator('[data-photo-nav="fwd"]').click();
  await page.waitForFunction(() => document.querySelector<HTMLImageElement>(
    '[data-photo-main] .swiper-slide-active img')?.naturalWidth === 1280);
  await page.screenshot({ path: join(artifacts, 'lightbox.png') });
  await page.keyboard.press('Escape');
  await box.waitFor({ state: 'detached' });
  assert.equal(await cells.count(), 2);
}

async function width(locator: Locator) {
  return locator.evaluate(async (img: HTMLImageElement) => {
    await img.decode();
    return img.naturalWidth;
  });
}

async function hoverMovie(card: Locator) {
  page.setDefaultTimeout(15_000);
  const picture = card.locator('[data-media-pic]');
  const preview = card.locator('video.hv[data-playing]');
  await picture.hover();
  await preview.waitFor();
  const playing = await preview.evaluate((v: HTMLVideoElement) => ({
    path: new URL(v.src).pathname, muted: v.muted, width: v.videoWidth,
  }));
  assert.equal(playing.path, '/stream');
  assert.ok(playing.muted && playing.width > 0);
  await page.screenshot({ path: join(artifacts, 'hover.png') });
  await page.locator('#q').hover();
  await card.locator('video.hv').waitFor({ state: 'detached' });
}

async function timelinePreview(video: Locator) {
  await page.locator('#stage media-play-button').click();
  await page.waitForFunction(() => document.querySelector<HTMLVideoElement>('#stage video.vjs-tech')?.paused);
  const progress = page.locator('#stage .vjs-progress-control');
  const preview = progress.locator('[data-player-seek-preview]');
  const image = preview.locator('img');
  const box = await progress.boundingBox();
  assert.ok(box);
  const point = (ratio: number) => page.mouse.move(box.x + box.width * ratio, box.y + box.height / 2);
  const first = (url: URL) => url.pathname === '/timeline' && url.searchParams.get('s') === '0';
  const requested = page.waitForRequest(req => first(new URL(req.url())));
  const returned = page.waitForResponse(res => first(new URL(res.url())));
  let release!: () => void;
  const held = new Promise<void>(resolve => { release = resolve });
  await page.route(first, async route => {
    await held;
    await route.continue();
  }, { times: 1 });
  try {
    await point(0.2);
    await requested;
    await video.hover();
  } finally {
    release();
  }
  assert.equal((await returned).status(), 200);
  await image.evaluate((node: HTMLImageElement) => node.decode());
  assert.ok(await preview.isHidden(), '指针已离开，迟到的帧不能再弹出');
  for (const [slot, ratio] of [0.2, 0.8].entries()) {
    await point(ratio);
    await preview.waitFor();
    await page.waitForFunction(wanted => {
      const img = document.querySelector<HTMLImageElement>('#stage [data-player-seek-preview] img');
      return img?.complete && img.naturalWidth > 0 && new URL(img.src).searchParams.get('s') === String(wanted);
    }, slot);
    const result = await image.evaluate((node: HTMLImageElement) => {
      const pixel = document.createElement('canvas').getContext('2d')!;
      pixel.drawImage(node, 0, 0);
      const [red, , blue] = pixel.getImageData(75, 50, 1, 1).data;
      return { source: node.src, width: node.naturalWidth, height: node.naturalHeight, red, blue };
    });
    assert.equal(new URL(result.source).searchParams.get('source'), 'webvtt');
    assert.equal(result.width, 320);
    assert.equal(result.height, 180);
    assert.ok(slot === 0 ? result.red! > result.blue! + 100 : result.blue! > result.red! + 100);
    const head = await page.request.head(result.source);
    assert.equal(head.status(), 200);
    const tag = head.headers().etag;
    assert.ok(tag);
    assert.equal((await page.request.get(result.source, { headers: { 'If-None-Match': tag } })).status(), 304);
    await page.screenshot({ path: join(artifacts, slot ? 'timeline-end.png' : 'timeline-start.png') });
  }
  await video.hover();
  await preview.waitFor({ state: 'hidden' });
  await closePlayback();
}

async function pauseAndSeek(video: Locator, repairedDuration?: number) {
  await page.locator('#stage media-play-button').click();
  await page.waitForFunction(() => document.querySelector<HTMLVideoElement>('#stage video.vjs-tech')?.paused);
  const info = await video.evaluate((node: HTMLVideoElement & { webkitAudioDecodedByteCount: number }) => ({
    duration: node.duration, audio: node.webkitAudioDecodedByteCount,
  }));
  if (repairedDuration !== undefined) assert.equal(info.duration, repairedDuration);
  else assert.equal(info.duration, 12);
  assert.ok(info.audio > 0, '样片没有解码出音轨');
  if (action === 'hls') secondSegment.resolve();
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
  return seconds;
}

async function importCaptions(card: Locator, video: Locator) {
  page.setDefaultTimeout(12_000);
  const seconds = await pauseAndSeek(video);
  const menu = page.locator('#stage [data-player-quality]>button');
  await menu.click();
  await page.locator('#stage [data-player-subtitles]').click();
  await page.locator('[data-subtitle-track]').filter({ hasText: '简体中文' }).click();
  await page.locator('.vjs-peach-captions').filter({ hasText: '本地示例' }).waitFor();
  const converted = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/subtitles/convert');
  const saved = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/player/memory' && response.request().method() === 'PUT'
    && response.request().postDataJSON().track?.name === 'Demo.ass');
  const chooser = page.waitForEvent('filechooser');
  await page.locator('[data-subtitle-file]').click();
  const text = '\ufeff[Events]\r\nFormat: Start,End,Text\r\nDialogue: 0:00:00.00,0:00:11.99,新字幕,第二句';
  await (await chooser).setFiles({ name: 'Demo.ass', mimeType: 'text/plain', buffer: Buffer.from(text, 'utf16le') });
  const vtt = 'WEBVTT\n\n00:00:00.000 --> 00:00:11.990\n新字幕,第二句\n';
  const [conversion, selection] = await Promise.all([converted, saved]);
  assert.equal(conversion.status(), 200);
  assert.match(conversion.headers()['content-type'] ?? '', /^text\/vtt/);
  assert.equal(selection.status(), 200);
  assert.equal(selection.request().postDataJSON().track.text, vtt);
  const memory = await (await page.request.get(selection.url())).json();
  assert.equal(memory.tracks.length, 1);
  const key = memory.tracks[0].key;
  assert.equal(memory.selected, key);
  const overlay = page.locator('.vjs-peach-captions').filter({ hasText: '新字幕,第二句' });
  await overlay.waitFor();
  await page.screenshot({ path: join(artifacts, 'captions.png') });
  await page.locator('[data-subtitle-timing]').click();
  const changed = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/player/memory' && response.request().method() === 'PUT'
    && response.request().postDataJSON().subtitle_offsets?.[key] === 500);
  await page.locator('[data-offset-action="later"]').click();
  const offset = await changed;
  assert.equal(offset.status(), 200);
  assert.equal((await (await page.request.get(offset.url())).json()).subtitle_offsets[key], 500);
  const shifted = () => page.waitForFunction(expected => {
    const node = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return node && [...node.textTracks].some(t =>
      t.mode === 'showing' && t.id === expected && t.cues?.[0]?.startTime === 0.5);
  }, key);
  await shifted();
  await page.screenshot({ path: join(artifacts, 'timing.png') });
  await menu.click();
  await closePlayback();
  const restored = page.waitForResponse(response =>
    new URL(response.url()).pathname.startsWith('/api/subtitles/memory/track/'));
  await card.locator('[data-media-title]').click();
  await atPosition(seconds);
  assert.equal(await (await restored).text(), vtt);
  await shifted();
  await overlay.waitFor();
  await page.screenshot({ path: join(artifacts, 'restored.png') });
  await closePlayback();
}

async function seekAndResume(card: Locator, video: Locator, playlist?: string, repairedDuration?: number) {
  const seconds = await pauseAndSeek(video, repairedDuration);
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
  if (playlist) {
    const late = await page.request.get(new URL(playlist, page.url()).toString());
    assert.equal(late.status(), 410);
  }
  await card.locator('[data-media-title]').click();
  await atPosition(seconds);
  await page.screenshot({ path: join(artifacts, 'reopened.png') });
  const src = new URL(await video.evaluate((node: HTMLVideoElement) => node.currentSrc));
  if (playlist) {
    assert.equal(src.protocol, 'blob:');
    await closePlayback();
    return;
  }
  assert.equal(src.pathname, '/stream');
  const request = { headers: { Range: 'bytes=3-19' } };
  const head = await page.request.head(src.toString(), request);
  assert.equal(head.status(), 206);
  assert.equal(head.headers()['content-length'], '17');
  const part = await page.request.get(src.toString(), request);
  assert.equal(part.status(), 206);
  assert.equal((await part.body()).length, 17);
  if (action === 'seek') assert.equal((await part.body()).toString('hex'), requiredEnv('PEACH_E2E_RANGE'));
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

async function closeWhilePlanning() {
  const card = page.locator('#grid [data-media-card]').filter({ hasText: /fourthmovie/i });
  const open = () => card.locator('[data-media-title]').click();
  const isPlan = (url: string) => new URL(url).pathname === '/api/stream-plan';
  const request = page.waitForRequest(r => isPlan(r.url()));
  await open();
  const probing = await request;
  const marker = join(requiredEnv('PEACH_E2E_IMPORT_ROOT'), '..', 'probe-registered');
  const limit = Date.now() + 12000;
  while (!await access(marker).then(() => true, () => false)) {
    assert.ok(Date.now() < limit, 'the local probe did not register');
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  const cancelled = page.waitForResponse(r => new URL(r.url()).pathname === '/api/stream-cancel');
  const detached = page.waitForEvent('requestfailed', r => r === probing);
  await page.screenshot({path: join(artifacts, 'plan-pending.png')});
  await closePlayback();
  assert.equal((await (await cancelled).json()).cancelled, 1);
  assert.match((await detached).failure()?.errorText ?? '', /ERR_ABORTED/);
  const old = await page.request.get(probing.url());
  assert.equal(old.status(), 410);
  assert.deepEqual(await old.json(), { error: 'stream cancelled' });

  const next = page.waitForResponse(r => isPlan(r.url()));
  await open();
  const plan = await next;
  assert.equal(plan.status(), 200);
  assert.notEqual(new URL(plan.url()).searchParams.get('session'), new URL(probing.url()).searchParams.get('session'));
  assert.equal((await plan.json()).protocol, 'range');
  const video = page.locator('#stage video.vjs-tech');
  await video.waitFor({state: 'attached'});
  await video.evaluate((node: HTMLVideoElement) => { node.muted = true });
  await page.locator('#stage media-play-button').click();
  await page.waitForFunction(() => {
    const node = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return node && node.videoWidth > 0 && node.currentTime > 0.15;
  });
  await page.screenshot({path: join(artifacts, 'plan-reopened.png')});
  await closePlayback();
}

async function closePlayback() {
  const cancelled = page.waitForResponse(response =>
    new URL(response.url()).pathname === '/api/stream-cancel' && response.request().method() === 'POST');
  await page.locator('#closeStage').click();
  await page.locator('#stage[open]').waitFor({ state: 'detached' });
  assert.equal((await cancelled).status(), 200);
}

async function startLoudness() {
  await page.locator('#settingsBtn').click();
  await page.locator('#settingsPanel [data-tab="browsing"]').click();
  await page.locator('[data-copy-key="settings.preferencesPanel.playbackLoudness"]').click();
  await page.locator('#settingsClose').click();
  await page.locator('#settingsPanel').waitFor({ state: 'hidden' });
}

async function recentPlayback(video: Locator, ready: Promise<number>) {
  const gain = await ready;
  assert.ok(Number.isFinite(gain) && gain <= 6);
  const activity = page.waitForResponse(r => new URL(r.url()).pathname === '/api/activity' && r.ok());
  const seconds = await pauseAndSeek(video);
  const receipt = await (await activity).json();
  assert.ok(receipt.play_seconds > 0);
  await closePlayback();
  const recent = page.waitForResponse(r => new URL(r.url()).pathname === '/api/player/recent');
  await page.locator('#notificationCenter').click();
  const response = await recent;
  assert.ok(response.ok());
  assert.equal(response.headers()['cache-control'], 'no-store');
  const items = (await response.json()).items;
  assert.equal(items.length, 1);
  assert.equal(items[0].key, 'item:1');
  assert.equal(items[0].position.seconds, seconds);
  await page.locator('[data-notification-categories] button').filter({ hasText: '观看' }).click();
  const card = page.locator('[data-notification-presentation="resume"]');
  await card.filter({ hasText: /fourthmovie/i }).waitFor();
  await page.screenshot({ path: join(artifacts, 'history.png') });
}

async function continueWatching() {
  const recent = page.waitForResponse(r => new URL(r.url()).pathname === '/api/player/recent');
  await page.locator('#notificationCenter').click();
  const items = (await (await recent).json()).items;
  assert.equal(items.length, 1);
  const seconds = items[0].position.seconds;
  assert.ok(Math.abs(seconds - 6) < 0.5);
  await page.locator('[data-notification-categories] button').filter({ hasText: '观看' }).click();
  const card = page.locator('[data-notification-presentation="resume"]').filter({ hasText: /fourthmovie/i });
  const started = page.waitForResponse(r => new URL(r.url()).pathname === '/api/play' && r.ok());
  // 自动播放不会停在恢复点。先监听 seeked，在第一帧就绪时记录位置，避免轮询错过它。
  const restored = await page.evaluateHandle(() => {
    const sample: { time?: number } = {};
    const observe = (event: Event) => {
      const video = event.target;
      if (video instanceof HTMLVideoElement && video.matches('#stage video.vjs-tech')
          && !video.seeking && video.readyState >= 2) {
        sample.time = video.currentTime;
        document.removeEventListener('seeked', observe, true);
      }
    };
    document.addEventListener('seeked', observe, true);
    return sample;
  });
  await card.getByRole('button', { name: '继续观看' }).click();
  await page.waitForFunction(sample => sample.time !== undefined, restored);
  const position = await restored.evaluate(sample => sample.time);
  assert.ok(position !== undefined && Math.abs(position - seconds) < 0.1, String(position));
  await restored.dispose();
  await started;
  await page.screenshot({ path: join(artifacts, 'continued.png') });
  await closePlayback();
}

async function openExternal() {
  const video = page.locator('#stage video.vjs-tech');
  await video.waitFor({ state: 'attached' });
  const selector = page.locator('[data-local-playback] button[aria-haspopup="listbox"]');
  await selector.click();
  await page.getByRole('option', { name: '网络播放地址 / VR', exact: true }).click();
  await page.screenshot({ path: join(artifacts, 'player-choice.png') });
  const grants = page.waitForResponse(r => new URL(r.url()).pathname === '/api/external-playback');
  await page.getByRole('button', { name: '使用外部播放器打开', exact: true }).click();
  const granted = await grants;
  assert.equal(granted.status(), 200);
  assert.equal(granted.headers()['cache-control'], 'no-store');
  const result = await granted.json();
  assert.equal(result.expires_in, 21600);
  const field = page.getByRole('textbox', { name: '网络播放地址' });
  await field.waitFor();
  const url = new URL(await field.inputValue());
  assert.equal(url.pathname, '/external-stream/1');
  assert.ok(url.origin === new URL(page.url()).origin);
  assert.ok(url.href === new URL(result.url, page.url()).href);
  await page.screenshot({ path: join(artifacts, 'player-link.png'), mask: [field] });
  const headers = { Range: 'bytes=4-11' };
  const head = await page.request.head(url.href, { headers });
  const read = await page.request.get(url.href, { headers });
  assert.equal(head.status(), 206);
  assert.equal(read.status(), 206);
  assert.equal(head.headers()['content-range'], read.headers()['content-range']);
  assert.equal((await read.body()).byteLength, 8);
  const playlist = await page.request.get(new URL(result.playlist, page.url()).href);
  assert.equal(playlist.status(), 200);
  assert.equal(playlist.headers()['referrer-policy'], 'no-referrer');
  assert.ok((await playlist.text()).trimEnd().endsWith(url.href));
  await page.locator('#closeStage').click();
  await page.locator('#stage[open]').waitFor({ state: 'detached' });
}

async function catalogBrowse() {
  const grid = page.locator('#grid [data-media-card][data-id]');
  await grid.first().waitFor();
  const sorted = (offset: boolean) => page.waitForResponse(response => {
    const url = new URL(response.url());
    const query = url.searchParams;
    return url.pathname === '/api/items' && query.get('sort') === 'new' && query.get('dir') === 'asc'
      && query.has('offset') && (Number(query.get('offset')) > 0) === offset && !query.get('q')
      && !query.get('orient') && Number(query.get('limit')) > 1;
  });
  await page.locator('#catalogFilter [data-entity-sort="new"]').click();
  const summary = (term: string) => page.waitForResponse(response => {
    const url = new URL(response.url());
    const params = url.searchParams;
    return url.pathname === '/api/items' && params.get('summary_only') === '1'
      && (params.get('q') || '') === term && (!!term || (params.get('sort') === 'new' && params.get('dir') === 'asc'));
  });
  const overall = summary('');
  const start = sorted(false);
  const more = sorted(true);
  await page.locator('[data-sort-direction-menu] [data-filter-option="asc"]').click();
  const first = await (await start).json();
  assert.equal((await (await overall).json()).total, 131);
  assert.equal(first.total, null);
  assert.equal(first.has_more, true);
  assert.equal(first.items[0].id, 1);
  await page.locator('#grid [data-media-card][data-id="1"]').waitFor();
  await grid.last().scrollIntoViewIfNeeded();
  const next = await more;
  const continuation = await next.json();
  assert.equal(continuation.total, null);
  assert.equal(new URL(next.url()).searchParams.get('count'), '0');
  const ids = [...first.items, ...continuation.items].map(item => item.id);
  assert.deepEqual(ids, Array.from({ length: ids.length }, (_, index) => index + 1));
  await page.locator(`#grid [data-media-card][data-id="${ids.at(-1)}"]`).waitFor({ state: 'attached' });
  await page.screenshot({ path: join(artifacts, 'catalog-sorted.png') });
  const field = page.locator('#q');
  await field.fill('小米');
  await page.locator('[data-search-group][data-kind="performer"] [data-search-option]').filter({ hasText: 'Mira Example' }).first().waitFor();
  await page.screenshot({ path: join(artifacts, 'catalog-alias.png') });
  const found = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/api/items' && url.searchParams.get('q') === '小米' && url.searchParams.has('offset')
      && !url.searchParams.get('orient');
  });
  const filtered = summary('小米');
  await field.press('Enter');
  const result = await (await found).json();
  assert.equal((await (await filtered).json()).total, 1);
  assert.equal(result.total, null);
  assert.equal(result.has_more, false);
  assert.deepEqual(result.items.map((item: { id: number }) => item.id), [1]);
  const target = grid.filter({ hasText: /fourthmovie/i });
  await target.waitFor();
  assert.equal(await grid.count(), 1);
  await page.reload();
  await target.waitFor();
  assert.equal(await field.inputValue(), '小米');
  assert.equal(await grid.count(), 1);
  await page.screenshot({ path: join(artifacts, 'catalog-filter.png') });
}

async function browseEditions() {
  const card = page.locator('#grid [data-media-card]').filter({ hasText: /DOC-345/ });
  await card.first().waitFor();
  assert.equal(await card.count(), 1);
  assert.deepEqual(await card.locator('[data-media-group]').allTextContents(), ['2 个版本']);
  // 同组只留排序中的第一张，点击打开的是卡片自身，队列种子并不指定播放项。
  assert.equal(await card.getAttribute('data-id'), '1');
  const queue = page.waitForResponse(response => new URL(response.url()).pathname === '/api/editions');
  await card.locator('[data-media-title]').click();
  const editions = await (await queue).json();
  assert.equal(editions.count, 2);
  assert.deepEqual(editions.items.map((row: { id: number }) => row.id), [1, 2, 3]);
  const item = (id: number) => page.locator(`#stage [data-queue-item="${id}"]`);
  const active = (id: number) => page.locator(`#stage [data-queue-item="${id}"][aria-current="true"]`);
  const decoded = (width: number) => page.waitForFunction(expected => {
    const v = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return v && v.readyState >= 2 && v.videoWidth === expected;
  }, width);
  await active(1).waitFor();
  await decoded(1280);
  assert.equal(await page.locator('#stage [data-queue-item]').count(), 3);
  await page.locator('#stage [data-media-next-row] [data-media-card][data-id="4"]').waitFor({ state: 'attached' });
  await page.screenshot({ path: join(artifacts, 'detail-parts.png') });
  await item(3).click();
  await active(3).waitFor();
  await decoded(1920);
  await page.screenshot({ path: join(artifacts, 'detail-version.png') });
  await item(2).click();
  await active(2).waitFor();
  await decoded(1280);
  await closePlayback();
  await card.waitFor();
  const parts = page.waitForResponse(response => new URL(response.url()).pathname === '/api/parts');
  await page.goto(new URL('/assets/1?parts=1', page.url()).href);
  const order = await (await parts).json();
  assert.deepEqual(order.items.map((row: { id: number }) => row.id), [1, 2]);
  await active(1).waitFor();
  await item(2).click();
  await active(2).waitFor();
  await decoded(1280);
  assert.equal(await page.locator('#stage [data-queue-item]').count(), 2);
  await page.screenshot({ path: join(artifacts, 'detail-queue.png') });
  await closePlayback();
}

async function browsePlaylists() {
  const cards = page.waitForResponse(response => new URL(response.url()).pathname === '/api/playlists');
  await page.goto(new URL('/playlists', page.url()).href);
  const [card] = (await (await cards).json()).items;
  assert.equal(card.current_asset_id, 2);
  assert.equal(card.preview_asset_id, 2);
  assert.equal(card.item_count, 3);
  const open = page.locator('[data-playlist-card="1"] [data-mix-open]');
  const active = (id: number) => page.locator(`#stage [data-queue-item="${id}"][aria-current="true"]`);
  const frame = () => page.waitForFunction(() => {
    const player = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return player && player.readyState >= 2 && player.videoWidth > 0;
  });
  await open.waitFor();
  await page.screenshot({ path: join(artifacts, 'lists-card.png') });
  await open.click();
  await active(2).waitFor();
  await frame();
  const missing = page.locator('#stage [data-queue-item="1"][data-queue-vanished]');
  await missing.waitFor();
  assert.ok(await missing.isDisabled());
  assert.deepEqual(await page.locator('#stage [data-queue-item]').evaluateAll(rows => rows.map(row =>
    row.getAttribute('data-queue-item'))), ['1', '2', '3']);
  await page.screenshot({ path: join(artifacts, 'lists-missing.png') });
  const progress = page.waitForResponse(response => {
    const req = response.request();
    return new URL(response.url()).pathname === '/api/playlist' && req.method() === 'POST'
      && req.postDataJSON().action === 'progress' && req.postDataJSON().asset_id === 3;
  });
  await page.locator('#stage [data-queue-item="3"]').click();
  await active(3).waitFor();
  await frame();
  assert.equal((await (await progress).json()).playlist.current_asset_id, 3);
  await closePlayback();
  await open.waitFor();
  const refreshed = page.waitForResponse(response => new URL(response.url()).pathname === '/api/playlists');
  await page.reload();
  assert.equal((await (await refreshed).json()).items[0].preview_asset_id, 3);
  await open.click();
  await active(3).waitFor();
  await frame();
  await page.screenshot({ path: join(artifacts, 'lists-return.png') });
  await closePlayback();
}

async function browseStatistics() {
  const overview = page.waitForResponse(response => new URL(response.url()).pathname === '/api/stats');
  await page.goto(new URL('/stats?tab=coverage', page.url()).href);
  const totals = (await (await overview).json()).attribution;
  assert.equal(totals.videos, 2);
  assert.equal(totals.code, 1);
  const metric = (state: string) => page.locator(`#stats a[href*="metric=code"][href*="state=${state}"]`);
  await metric('missing').waitFor();
  await page.screenshot({ path: join(artifacts, 'stats-coverage.png') });
  for (const [state, id, title] of [['missing', 2, 'second-movie.mp4'], ['present', 1, 'fourthmovie.mp4']] as const) {
    const request = page.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/api/stats/items' && url.searchParams.get('field') === 'code'
        && url.searchParams.get('state') === state;
    });
    await metric(state).click();
    const result = await (await request).json();
    assert.equal(result.total, 1);
    assert.equal(result.page, 1);
    assert.deepEqual(result.items.map((item: { id: number }) => item.id), [id]);
    assert.ok(!('path' in result.items[0]));
    await page.locator('#stats').getByText(title, { exact: true }).first().waitFor();
    assert.equal(await page.locator('#stats').getByText('missing.mp4', { exact: true }).count(), 0);
    await page.screenshot({ path: join(artifacts, `stats-${state}.png`) });
    await page.locator('#stats [data-copy-key="manage.stats.coverageSummary"]').click();
    await metric('missing').waitFor();
  }
}

async function browseTaste() {
  const windowResult = (window: string) => page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname === '/api/taste' && url.searchParams.get('window') === window;
  });
  let submits = 0;
  page.on('request', req => {
    if (req.method() === 'POST' && new URL(req.url()).pathname === '/api/taste/refresh') submits += 1;
  });
  const first = windowResult('all');
  await page.goto(new URL('/taste', page.url()).href);
  const data = await (await first).json();
  assert.equal(data.summary.peach_items, 2);
  assert.equal(data.summary.history_visits, 0);
  assert.equal(data.browsers.length, 1);
  assert.ok(data.browsers[0].path.includes('synthetic-home'));
  await page.getByRole('tab', { name: 'Peach 观看与评价' }).click();
  const figure = page.locator('#taste-peach-viewing b').first();
  await figure.filter({ hasText: /^2$/ }).waitFor();
  await page.screenshot({ path: join(artifacts, 'taste-all.png') });
  const week = windowResult('7d');
  await page.locator('[aria-haspopup="listbox"]').filter({ hasText: '全部时间' }).click();
  await page.getByRole('option', { name: '最近 7 天' }).click();
  const current = await (await week).json();
  assert.equal(current.summary.peach_items, 1);
  assert.equal(current.summary.peach_seconds, 8);
  await figure.filter({ hasText: /^1$/ }).waitFor();
  const refresh = page.waitForResponse(r => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/taste/refresh');
  const refreshed = page.waitForResponse(async response => {
    const url = new URL(response.url());
    return url.pathname === '/api/taste' && url.searchParams.get('window') === '7d'
      && (await response.json()).summary.history_visits === 1;
  });
  await page.locator('[data-guide-target="history-import"]').getByRole('button', { name: '读取浏览器记录' }).click();
  const start = await refresh;
  assert.equal(start.status(), 200);
  assert.deepEqual(start.request().postDataJSON(), { window: '7d', background: true });
  const latest = await (await refreshed).json();
  assert.equal(latest.summary.peach_items, 1);
  assert.equal(latest.summary.history_visits, 1);
  assert.equal(latest.summary.history_sources, 1);
  assert.ok(!JSON.stringify(latest).includes('Synthetic metadata'));
  assert.ok(!JSON.stringify(latest).includes('https://example.test/local'));
  await figure.filter({ hasText: /^1$/ }).waitFor();
  await page.screenshot({ path: join(artifacts, 'taste-week.png') });
  assert.equal(submits, 1);
}

async function applyFolderRule() {
  await page.goto(new URL('/?browse=folders&loc=local', page.url()).href);
  const tree = await page.request.get(new URL('/api/folders?loc=local', page.url()).href);
  assert.ok(tree.ok());
  const root = (await tree.json()).roots[0];
  await page.locator('#catalogFolderHeader').getByRole('button', { name: root.name, exact: true }).click();
  await page.waitForFunction(id => new URLSearchParams(location.search).get('folder') === id, root.id);
  await page.locator('#grid [data-media-card]').first().waitFor();
  await page.getByRole('button', { name: '设置目录用途', exact: true }).click();
  const rule = page.getByRole('dialog', { name: '设置目录用途', exact: true });
  await rule.locator('[aria-haspopup="listbox"]').click();
  await page.getByRole('option', { name: '创作者／账号' }).click();
  await rule.getByRole('textbox', { name: /关联名称/ }).fill('Demo');
  const planned = page.waitForResponse(r => new URL(r.url()).pathname === '/api/folders/preview');
  await rule.getByRole('button', { name: '预览影响', exact: true }).click();
  const preview = await (await planned).json();
  assert.deepEqual([preview.total, preview.applicable, preview.conflicts.map((row: { id: number }) => row.id)], [2, 1, [2]]);
  await rule.getByRole('region', { name: '目录用途影响范围' }).waitFor();
  await page.screenshot({ path: join(artifacts, 'folder-preview.png') });
  const applied = page.waitForResponse(r => new URL(r.url()).pathname === '/api/folders/rule');
  await rule.getByRole('button', { name: '保存目录用途', exact: true }).click();
  const response = await applied;
  assert.equal(response.request().postDataJSON().plan_version, preview.plan_version);
  assert.equal(response.request().postDataJSON().expected_revision, 0);
  assert.deepEqual(await response.json(), { ok: true, applied: 1, conflicts: 1 });
  await rule.waitFor({ state: 'hidden' });
  await page.reload();
  await page.locator('#grid [data-media-card]').first().waitFor();
  const saved = await page.request.get(new URL('/api/folders?loc=local&folder=' + root.id, page.url()).href);
  const data = await saved.json();
  assert.deepEqual([data.rules_revision, data.rule.name, data.conflicts[0].id], [1, 'Demo', 2]);
  await page.screenshot({ path: join(artifacts, 'folder-saved.png') });
}

async function waitForTaskState(id: string, target: 'paused' | 'succeeded', timeout: number) {
  const observed = await page.evaluate(async ({ id, target, timeout }) => {
    const deadline = performance.now() + timeout;
    const signal = AbortSignal.timeout(timeout);
    for (;;) {
      const reply = await fetch('/api/tasks/' + id, { cache: 'no-store', signal });
      if (!reply.ok) throw new Error('读取原任务失败 ' + reply.status);
      const { run } = await reply.json();
      if (String(run?.id) !== id) throw new Error('返回的任务编号不一致');
      if (['failed', 'cancelled', 'interrupted'].includes(run.status)) throw new Error(run.status);
      const state = target === 'paused' ? run.control?.state : run.status;
      if (state === target) return state;
      const remaining = deadline - performance.now();
      if (remaining <= 0) throw new Error('原任务未达到目标状态 ' + target);
      await new Promise(resolve => window.setTimeout(resolve, Math.min(remaining, 250)));
    }
  }, { id, target, timeout });
  assert.equal(observed, target);
}

async function restartableJob(action: 'pause' | 'resume') {
  const id = requiredEnv('PEACH_E2E_SCAN_ID');
  const row = page.locator('[data-task-key="feed-check"][data-run-id="' + id + '"]');
  const button = row.locator('[data-copy-key="tasks.control.action.' + action + '"]');
  await button.waitFor();
  if (action === 'resume') await page.screenshot({ path: join(artifacts, 'job-reopened.png') });
  const url = '/api/tasks/' + id;
  const control = page.waitForResponse(r => new URL(r.url()).pathname === url + '/control');
  await button.click();
  const response = await control;
  assert.equal(response.status(), 200, await response.text());
  assert.equal(response.request().postDataJSON().action, action);
  assert.equal(String((await response.json()).run.id), id);
  await waitForTaskState(id, action === 'pause' ? 'paused' : 'succeeded', 25_000);
  if (action === 'pause') await row.locator('[data-copy-key="tasks.control.action.resume"]').waitFor();
  else {
    const done = page.locator('[data-task-key="feed-check"][data-run-id="' + id + '"][data-status="succeeded"]');
    await done.waitFor();
    assert.equal(await row.count(), 1);
    await page.reload();
    await row.waitFor();
    assert.equal(await row.getAttribute('data-status'), 'succeeded');
    assert.equal(await row.count(), 1);
  }
  await page.screenshot({ path: join(artifacts, action === 'pause' ? 'job-paused.png' : 'job-done.png') });
}

async function sourceCollection() {
  const dashboard = page.waitForResponse(r => new URL(r.url()).pathname === '/api/scraping');
  await page.goto(new URL('/sources#hd-cover', page.url()).href);
  const { sources } = await (await dashboard).json();
  assert.ok(sources.some((row: { source: string }) => row.source === 'dmm'));
  for (const source of sources) {
    for (const key of ['cookie', 'cookies_text', 'api_key']) assert.ok(!(key in source));
  }
  const form = page.getByRole('form', { name: '高清封面', exact: true });
  await form.getByRole('textbox', { name: '馆藏番号' }).fill('PCHX-702');
  const started = page.waitForResponse(r => new URL(r.url()).pathname === '/api/scraping/cover'
    && r.request().method() === 'POST');
  await form.getByRole('button', { name: '抓取封面' }).click();
  const reply = await started;
  assert.ok(reply.ok(), await reply.text());
  assert.equal(reply.request().postDataJSON().code, 'PCHX-702');
  await form.getByText(/复用 24 小时内核验过的本机封面/).waitFor({ timeout: 15000 });
  const result = await (await page.request.get(new URL('/api/scraping/cover', page.url()).href)).json();
  assert.equal(result.status, 'complete');
  assert.equal(result.requests, 0);
  assert.equal(result.bytes, 0);
  assert.deepEqual([result.width, result.height], [1600, 1000]);
  await form.screenshot({ path: join(artifacts, action + '.png') });
  await page.goto(new URL('/assets/1', page.url()).href);
  const toggle = page.locator('#stage [data-jav-preview-toggle]');
  await toggle.waitFor({ timeout: 12000 });
  if (await toggle.getAttribute('aria-pressed') === 'false') await toggle.click();
  const strip = page.locator('#stage [data-media-thumbnails]');
  for (const n of [1, 2]) {
    const small = strip.locator('img[src^="/sample-thumb"][src$="n=' + n + '"]');
    await small.waitFor();
    assert.equal(await width(small), 640);
    await small.click();
    const current = page.locator('#stage img[data-catalog-picture][src$="n=' + n + '"]');
    await current.waitFor();
    assert.equal(await width(current), n === 1 ? 880 : 1020);
    assert.ok((await current.getAttribute('src'))!.startsWith('/sample-image?code=PCHX-702&'));
  }
  await page.screenshot({ path: join(artifacts, 'source-samples.png') });
  await strip.locator('[data-media-thumbnail="-2"]').click();
  await page.waitForFunction(() => {
    const video = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return video && video.readyState >= 2 && video.videoWidth > 0;
  });
  await closePlayback();
}

async function collectSidecar() {
  await scanFolder();
  const home = page.waitForResponse(r => new URL(r.url()).pathname === '/api/items' && !r.url().includes('summary_only=1'));
  await page.goto(new URL('/?thumb=0', page.url()).href);
  const { items } = await (await home).json();
  assert.equal(items.length, 1);
  assert.equal(items[0].id, 1);
  if (action === 'scan-release-online') {
    assert.equal(items[0].code, '865TEST-3201');
    assert.equal(items[0].catalog_title, '灯塔记录');
    assert.equal(items[0].studio, 'Test Studio');
    const result = page.locator('#grid [data-media-card]').filter({ hasText: '灯塔记录' });
    await result.waitFor({ timeout: 10_000 });
    assert.match(await result.innerText(), /865TEST-3201/);
    assert.doesNotMatch(await result.innerText(), /错误分卷|03202/);
    await page.screenshot({ path: join(artifacts, 'release-online.png') });
    return;
  }
  if (action === 'scan-nfo-release') {
    assert.equal(items[0].code, '865TEST-3201');
    assert.equal(items[0].catalog_title, '灯塔记录');
    const card = page.locator('#grid [data-media-card]').filter({ hasText: '865TEST-03201-javgg.net.mp4' });
    await card.waitFor();
    const open = card.getByRole('button', { name: '打开 865TEST-03201-javgg.net.mp4详情' });
    await open.press('Enter');
    await page.locator('#stage [data-item-edit-open]').click();
    const editor = page.locator('[data-item-edit-dialog]');
    assert.equal(await editor.locator('[data-edit-row="title"] input').inputValue(), '灯塔记录');
    await page.screenshot({ path: join(artifacts, 'release-code.png') });
    await page.keyboard.press('Escape');
    await editor.waitFor({ state: 'detached' });
    await closePlayback();
    await card.getByRole('button', { name: '865TEST-03201-javgg.net.mp4', exact: true }).click();
    await page.locator('#stage [data-item-edit-open]').waitFor();
    await closePlayback();
    return;
  }
  if (action === 'scan-nfo-uncoded') {
    assert.equal(items[0].catalog_title, null);
    const card = page.locator('#grid [data-media-card]').filter({ hasText: 'fourthmovie.mp4' });
    await card.waitFor();
    assert.ok(await width(card.locator('img[src^="/poster"]').first()) > 0);
    await page.screenshot({ path: join(artifacts, 'nfo-uncoded.png') });
    return;
  }
  const first = action === 'scan-nfo';
  const expected = first ? '海岸记录 & 片段' : '手工保留的标题';
  await page.locator('#grid [data-media-card]').waitFor();
  assert.equal(items[0].catalog_title, expected);
  const card = page.locator('#grid [data-media-card]').filter({ hasText: expected });
  await card.waitFor({ timeout: 10_000 });
  const art = card.locator('img').first();
  assert.ok(await width(art) > 0);
  await page.screenshot({ path: join(artifacts, first ? 'nfo-image.png' : 'nfo-kept.png') });
  await page.goto(new URL('/assets/1', page.url()).href);
  await page.waitForFunction(() => {
    const video = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return video && video.readyState >= 2 && video.videoWidth > 0;
  });
  await page.locator('#stage [data-item-edit-open]').click();
  const editor = page.locator('[data-item-edit-dialog]');
  const field = editor.locator('[data-edit-row="title"]');
  assert.equal(await field.locator('input').inputValue(), expected);
  if (first) {
    await field.locator('input').fill('手工保留的标题');
    const save = page.waitForResponse(r => new URL(r.url()).pathname === '/api/item-edit' && r.request().method() === 'POST');
    await editor.locator('[data-modal-confirm]').click();
    const saved = await save;
    assert.equal(saved.status(), 200, await saved.text());
  } else {
    await field.locator('[data-edit-source][data-owner="user"]').waitFor();
    await page.screenshot({ path: join(artifacts, 'nfo-done.png') });
    await page.keyboard.press('Escape');
  }
  await editor.waitFor({ state: 'detached' });
  await closePlayback();
}

async function scanFolder() {
  const metadata = action.startsWith('scan-nfo') || action === 'scan-release-online';
  const incremental = !metadata && action !== 'scan-full';
  const card = page.getByRole('region', { name: '扫描与采集', exact: true });
  await card.getByRole('button', { name: '更多同步方式', exact: true }).click();
  const menu = page.getByRole('menu', { name: '更多同步方式', exact: true });
  const title = metadata ? '仅补全影片资料' : incremental ? '仅发现新增文件' : '扫描全部文件';
  const started = page.waitForResponse(r => new URL(r.url()).pathname === '/api/library-processing'
    && r.request().method() === 'POST');
  await menu.getByText(title, { exact: true }).click();
  if (!incremental) {
    const dialog = page.getByRole('dialog', { name: title, exact: true });
    await dialog.getByRole('button', { name: title, exact: true }).click();
  }
  const response = await started;
  assert.equal(response.status(), 200, await response.text());
  const command = response.request().postDataJSON();
  assert.equal(command.stage, metadata ? 'metadata' : 'scan');
  assert.equal(command.incremental ?? false, incremental);
  const { run_id } = await response.json();
  assert.ok(Number(run_id) > 0);
  await waitForTaskState(String(run_id), 'succeeded', 30_000);
  await page.goto(new URL('/tasks', page.url()).href);
  const complete = page.locator('[data-task-key="library-processing"][data-run-id="' + run_id + '"][data-status="succeeded"]');
  await complete.waitFor();
  assert.equal(await complete.count(), 1);
  await page.screenshot({ path: join(artifacts, action + '.png') });
}

async function editPersonal(reopen: boolean) {
  const goto = async (path: string) => { await page.goto(new URL(path, page.url()).href) };
  const write = async (path: string, button: Locator, action?: string) => {
    const reply = page.waitForResponse(r => new URL(r.url()).pathname === path && r.request().method() === 'POST'
      && (!action || r.request().postDataJSON().action === action));
    await button.click();
    const result = await reply;
    assert.equal(result.status(), 200, await result.text());
    const body = await result.json();
    assert.equal(body.ok, true);
    return body;
  };
  await goto('/assets/1');
  const later = page.locator('#stageLater');
  if (!reopen) assert.equal((await write('/api/watch-later', later)).watch_later, true);
  await page.locator('#stageLater[aria-pressed="true"]').waitFor();
  await page.locator('#preferenceToggle').click();
  const reason = page.locator('#likeReason');
  if (!reopen) {
    await reason.fill('周末再看');
    const reply = await write('/api/preference', page.locator('#savePreference'));
    assert.equal(reply.like_reason, '周末再看');
  }
  await page.locator('#likeBtn[aria-pressed="true"]').waitFor();
  assert.equal(await reason.inputValue(), '周末再看');
  await page.screenshot({ path: join(artifacts, reopen ? 'personal-restored.png' : 'personal-mark.png') });
  if (!reopen) {
    for (const [id, operation] of [[1, 'create'], [2, 'add']] as const) {
      if (id === 2) await goto('/assets/2');
      await page.locator('#addPlaylist').click();
      const dialog = page.locator('[data-playlist-dialog="add"]');
      if (id === 1) await dialog.locator('input[name="name"]').fill('周末播放');
      else await dialog.locator('[data-pick-playlist="1"]').click();
      const reply = await write('/api/playlist', dialog.getByRole('button', { name: '保存', exact: true }), operation);
      assert.equal(reply.playlist.item_count, id);
      await dialog.waitFor({ state: 'hidden' });
    }
  }
  await goto('/playlists');
  const card = page.locator('[data-playlist-card="1"]');
  assert.ok((await card.innerText()).includes('周末播放'));
  await card.locator('[data-mix-open]').click();
  await page.locator('#stage [data-queue-item="1"][aria-current="true"]').waitFor();
  const order = () => page.locator('#stage [data-queue-row]').evaluateAll(nodes =>
    nodes.map(node => Number(node.getAttribute('data-queue-row'))));
  if (!reopen) {
    assert.deepEqual(await order(), [1, 2]);
    await page.locator('#stage [data-edit-playlist]').click();
    const sort = page.getByRole('dialog', { name: '调整播放顺序 · 周末播放' });
    await sort.locator('[data-tab="2"]').getByRole('button', { name: /上移/ }).click();
    const reply = await write('/api/playlist', sort.getByRole('button', { name: '保存顺序' }), 'reorder');
    assert.deepEqual(reply.playlist.items.map((row: { id: number }) => row.id), [2, 1]);
    await sort.waitFor({ state: 'hidden' });
  }
  assert.deepEqual(await order(), [2, 1]);
  await page.waitForFunction(() => {
    const video = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return video && video.readyState >= 2 && video.videoWidth > 0;
  });
  await page.screenshot({ path: join(artifacts, reopen ? 'personal-reopen.png' : 'personal-order.png') });
  await closePlayback();
  await goto('/watch-later?thumb=0');
  await page.locator('#grid [data-media-card]').filter({ hasText: /fourthmovie/ }).waitFor();
  assert.equal(await page.locator('#grid [data-media-card]').count(), 1);
  await page.getByRole('button', { name: '我的收藏', exact: true }).click();
  const saved = page.getByRole('dialog', { name: '我的收藏', exact: true });
  await saved.getByRole('tab', { name: '保存的筛选', exact: true }).click();
  if (!reopen) {
    await saved.getByRole('textbox', { name: '筛选名称' }).fill('我的待看');
    await write('/api/library-shortcuts', saved.getByRole('button', { name: '保存当前筛选' }), 'save_filter');
  }
  const filter = saved.getByRole('link', { name: '我的待看', exact: true });
  const address = new URL((await filter.getAttribute('href'))!, page.url());
  assert.equal(address.pathname, '/watch-later');
  assert.equal(address.searchParams.get('thumb'), '0');
  await page.screenshot({ path: join(artifacts, reopen ? 'personal-filter.png' : 'personal-save.png') });
}

async function editMovie() {
  await page.goto(new URL('/assets/1', page.url()).href);
  await page.waitForFunction(() => {
    const video = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
    return video && video.readyState >= 2 && video.videoWidth > 0;
  });
  await page.locator('#stage [data-item-edit-open]').click();
  const editor = page.locator('[data-item-edit-dialog]');
  const field = (name: string) => editor.locator('[data-edit-row="' + name + '"]');
  const title = field('title').locator('input');
  const tag = editor.locator('[data-detail-tag] [data-tag="合成场景"]');
  const captured: Array<string> = [];
  page.on('request', req => {
    const path = new URL(req.url()).pathname;
    if (req.method() === 'POST' && ['/api/item-cover', '/api/item-cover/restore', '/api/item-edit'].includes(path))
      captured.push(path);
  });
  if (action === 'edit-film') {
    await title.fill('手工标题');
    for (const [role, name] of [['performers', 'Mira Example'], ['studio', 'Peach Studio'], ['series', 'Demo Set']] as const) {
      const picker = field(role);
      await picker.getByRole('combobox').fill(name);
      await picker.locator('[data-entity-option="new"]').click();
      await picker.locator('[data-entity-name]').filter({ hasText: name }).waitFor();
    }
    await editor.locator('#tagPlus').click();
    await editor.locator('#tagPickSearch').fill('合成场景');
    await editor.locator('#tagPicker [data-pick="合成场景"]').waitFor();
    await editor.locator('#tagPickSearch').press('Enter');
    await tag.waitFor();
    await editor.locator('[data-cover-frame]').click();
    await editor.locator('[data-cover-undo]').waitFor();
  } else {
    assert.equal(await title.inputValue(), action === 'edit-restore' ? '手工标题' : '自动标题');
    await field('performers').locator('[data-entity-name]').filter({ hasText: 'Mira Example' }).waitFor();
    await field('studio').locator('[data-entity-name]').filter({ hasText: 'Peach Studio' }).waitFor();
    await field('series').locator('[data-entity-name]').filter({ hasText: 'Demo Set' }).waitFor();
    await tag.waitFor();
    if (action === 'edit-restore') {
      await field('title').locator('[data-edit-source][data-owner="user"]').waitFor();
      await page.screenshot({ path: join(artifacts, 'edit-kept.png') });
      await field('title').locator('[data-edit-restore]').click();
      await editor.locator('[data-cover-restore]').click();
    } else {
      assert.equal(await editor.locator('[data-cover-restore]').count(), 0);
      await page.screenshot({ path: join(artifacts, 'edit-collected.png') });
      await page.keyboard.press('Escape');
      await editor.waitFor({ state: 'detached' });
      await closePlayback();
      return;
    }
  }
  assert.deepEqual(captured, []);
  await page.screenshot({ path: join(artifacts, action + '.png') });
  const path = action === 'edit-film' ? '/api/item-cover' : '/api/item-cover/restore';
  const cover = page.waitForResponse(r => new URL(r.url()).pathname === path);
  const saved = page.waitForResponse(r => new URL(r.url()).pathname === '/api/item-edit');
  await editor.locator('[data-modal-confirm]').click();
  const image = await cover;
  assert.equal(image.status(), 200, await image.text());
  assert.equal((await image.json()).item.cover_user, action === 'edit-film');
  const response = await saved;
  assert.equal(response.status(), 200, await response.text());
  assert.equal(response.request().postDataJSON().id, 1);
  assert.deepEqual(captured, [path, '/api/item-edit']);
  if (action === 'edit-restore') assert.deepEqual(response.request().postDataJSON().restore, ['title']);
  else assert.equal((await response.json()).receipt.performers_added[0].created, true);
  await editor.waitFor({ state: 'detached' });
  await closePlayback();
}

async function mergeProfiles() {
  await page.goto(new URL('/performers/Mira%20Example', page.url()).href);
  await page.locator('[data-profile-edit-open]').first().click();
  await page.locator('[data-profile-merge]').click();
  const dialog = page.locator('[data-entity-merge-dialog]');
  await dialog.locator('[data-entity-picker] input').fill('Mira Other');
  const preview = page.waitForResponse(r => new URL(r.url()).pathname === '/api/entity-merge' && r.request().method() === 'GET');
  await dialog.locator('[data-entity-option]').filter({ hasText: 'Mira Other' }).first().click();
  const plan = await (await preview).json();
  assert.equal(plan.current.works, 1);
  assert.equal(plan.other.works, 1);
  assert.match(plan.token, /^[a-f0-9]{64}$/);
  await dialog.locator('[data-entity-merge-summary]').waitFor();
  await page.screenshot({ path: join(artifacts, 'edit-pair.png') });
  const submitted = page.waitForResponse(r => new URL(r.url()).pathname === '/api/entity-merge' && r.request().method() === 'POST');
  await dialog.locator('[data-modal-confirm]').click();
  const reply = await submitted;
  assert.equal(reply.status(), 200, await reply.text());
  const sent = reply.request().postDataJSON();
  assert.equal(sent.token, plan.token);
  assert.equal(sent.target_id, plan.current.id);
  assert.equal(sent.source_id, plan.other.id);
  assert.equal((await reply.json()).target.canonical_name, 'Mira Example');
  await dialog.waitFor({ state: 'detached' });
  await page.locator('[data-entity-card]').first().waitFor();
  await page.screenshot({ path: join(artifacts, 'edit-merged.png') });
}

async function recoverActivity() {
  const path = '/api/orphan-records';
  const read = () => page.waitForResponse(r => new URL(r.url()).pathname === path);
  const list = read();
  await page.goto(new URL('/data-cleanup/orphan-records', page.url()).href);
  const data = await (await list).json();
  const table = page.locator('#orphan-records');
  await table.waitFor();
  if (action === 'orphan-reopen') {
    assert.equal(data.total, 0);
    await table.locator('[data-orphan-target]').waitFor({ state: 'detached' });
    await page.goto(new URL('/assets/1', page.url()).href);
    await page.waitForFunction(() => {
      const video = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
      return video && video.readyState >= 2 && video.videoWidth > 0;
    });
    await page.screenshot({ path: join(artifacts, 'cleanup-playing.png') });
    await closePlayback();
    return;
  }
  assert.equal(data.total, 1);
  assert.equal(data.items[0].id, 2);
  assert.equal(data.items[0].records.rating, 4);
  assert.deepEqual(data.items[0].candidates.map((row: { id: number }) => row.id), [1]);
  const target = table.locator('[data-orphan-target]');
  await target.waitFor();
  assert.match(await target.innerText(), /fourthmovie/);
  await page.screenshot({ path: join(artifacts, 'cleanup-old.png') });
  const saved = page.waitForResponse(r => new URL(r.url()).pathname === path + '/attach');
  const reload = read();
  await table.locator('[data-orphan-target] + button').click();
  const post = await saved;
  assert.equal(post.status(), 200, await post.text());
  assert.deepEqual(post.request().postDataJSON(), { id: 2, target: 1 });
  assert.match((await post.json()).batch, /^user:reattach@\d+$/);
  assert.equal((await (await reload).json()).total, 0);
  await target.waitFor({ state: 'detached' });
  await page.screenshot({ path: join(artifacts, 'cleanup-attached.png') });
}

async function organizeMovie() {
  const restore = action === 'organize-rollback';
  const endpoint = '/api/organize';
  const initial = page.waitForResponse(r => new URL(r.url()).pathname === endpoint);
  await page.goto(new URL('/data-cleanup/organize', page.url()).href);
  const previous = (await (await initial).json()).last_batch;
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  let token = '';
  if (!restore) {
    assert.equal(previous, '');
    await page.locator('input[placeholder="{code}[ {title}]"]').fill('Demo-{definition}');
    const preview = page.waitForResponse(r => new URL(r.url()).pathname === endpoint + '/preview');
    await button('预览').click();
    const reply = await preview;
    assert.equal(reply.status(), 200, await reply.text());
    const plan = await reply.json();
    assert.equal(plan.counts.change, 1);
    assert.equal(plan.rows[0].asset_id, 1);
    assert.match(plan.rows[0].target_path, /Demo-480p\.mp4$/);
    assert.match(plan.token, /^[a-f0-9]{64}$/);
    token = plan.token;
    await button('执行整理').waitFor();
    await page.screenshot({ path: join(artifacts, 'organize-preview.png') });
  } else {
    assert.match(previous, /^organize-.+\.json$/);
  }
  await button(restore ? '回滚上一批' : '执行整理').click();
  const path = endpoint + (restore ? '/rollback' : '/apply');
  const sent = page.waitForResponse(r => new URL(r.url()).pathname === path && r.request().method() === 'POST');
  const finished = page.waitForResponse(async r => {
    if (new URL(r.url()).pathname !== endpoint || !r.ok()) return false;
    const job = await r.json();
    return job.status === 'failed' || (job.status === 'complete' && (restore ? 'restored' : 'moved') in job);
  });
  await page.locator('[data-modal-confirm]').click();
  const response = await sent;
  assert.equal(response.status(), 200, await response.text());
  const request = response.request().postDataJSON();
  assert.equal(request.confirm, true);
  if (restore) assert.equal(request.batch, previous);
  else assert.equal(request.token, token);
  const result = await (await finished).json();
  assert.equal(result.status, 'complete', result.error);
  assert.equal(result.failed, 0);
  assert.equal(restore ? result.restored : result.moved, 1);
  await button('回滚上一批').waitFor({ state: restore ? 'detached' : 'visible' });
  await page.screenshot({ path: join(artifacts, restore ? 'organize-restored.png' : 'organize-applied.png') });
  if (restore) {
    await page.goto(new URL('/assets/1', page.url()).href);
    await page.waitForFunction(() => {
      const video = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
      return video && video.readyState >= 2 && video.videoWidth > 0;
    });
    await closePlayback();
  }
}

async function repairMovie() {
  if (action === 'repair-reopen') {
    await page.goto(new URL('/assets/1', page.url()).href);
    const video = page.locator('#stage video.vjs-tech');
    await page.waitForFunction(() => {
      const el = document.querySelector<HTMLVideoElement>('#stage video.vjs-tech');
      return el && el.readyState >= 2 && el.videoWidth > 0;
    });
    await pauseAndSeek(video);
    const src = new URL(await video.evaluate((node: HTMLVideoElement) => node.currentSrc));
    assert.equal(src.origin, new URL(page.url()).origin);
    assert.equal(src.protocol, 'http:');
    const head = await page.request.get(src.href, { headers: { Range: 'bytes=0-65535' } });
    assert.equal(head.status(), 206);
    assert.ok((await head.body()).includes(Buffer.from('ctts')));
    await page.screenshot({ path: join(artifacts, 'repair-playing.png') });
    await closePlayback();
    return;
  }
  const path = '/api/media-repair';
  await page.goto(new URL('/data-cleanup/media-repair', page.url()).href);
  await page.getByRole('button', { name: '开始修复', exact: true }).click();
  const confirm = page.locator('[data-modal-confirm]');
  await confirm.waitFor();
  await page.screenshot({ path: join(artifacts, 'repair-library.png') });
  const post = page.waitForResponse(r => new URL(r.url()).pathname === path && r.request().method() === 'POST');
  const finished = page.waitForResponse(async r => {
    if (new URL(r.url()).pathname !== path || !r.ok()) return false;
    const data = await r.json();
    return data.status === 'complete' || data.status === 'failed';
  }, { timeout: 50000 });
  await confirm.click();
  const response = await post;
  assert.equal(response.status(), 200, await response.text());
  const request = response.request().postDataJSON();
  assert.equal(request.restart, true);
  assert.ok(request.library);
  const final = await (await finished).json();
  assert.equal(final.status, 'complete', final.error);
  assert.equal(final.library, request.library);
  assert.deepEqual([final.found, final.repaired, final.failed], [1, 1, 0]);
  await page.getByRole('button', { name: '开始修复', exact: true }).waitFor();
  await page.screenshot({ path: join(artifacts, 'repair-done.png') });
}

async function chooseAvatar() {
  page.setDefaultTimeout(15_000);
  await page.goto(new URL('/performers/' + encodeURIComponent('蒼野みら'), page.url()).href);
  const portrait = page.locator('[data-entity-portrait][data-entity-kind="performer"] img').first();
  const open = page.locator('[data-avatar-picker] button');
  await open.waitFor();
  // 首次进入时头像来自九宫格。先验证这次取图已经完成，再选择和裁切新头像。
  await portrait.waitFor();
  assert.ok(await width(portrait) > 0);
  if (action === 'avatar-save') {
    const initial = new URL(await portrait.evaluate((img: HTMLImageElement) => img.currentSrc));
    assert.equal(initial.pathname, '/avatar');
    assert.equal(initial.searchParams.get('id'), '1');
  }
  if (action === 'avatar-reopen') {
    await page.screenshot({ path: join(artifacts, 'avatar-done.png') });
  }
  const listing = page.waitForResponse(r => new URL(r.url()).pathname === '/api/avatar-choices');
  await open.click();
  const response = await listing;
  assert.ok(response.ok(), await response.text());
  const { entity_id, choices, names } = await response.json();
  assert.equal(entity_id, 71);
  assert.ok(names.includes('青野みら') && names.includes('美空あかり'));
  const choice = choices.find((row: { ref: string }) => row.ref === 'asset:1:cover');
  assert.ok(choice.version);
  assert.equal(choice.bases.length, 10);
  if (action === 'avatar-reopen') {
    const selected = page.locator('[data-avatar-choice][aria-selected="true"]');
    await selected.waitFor();
    assert.equal(await selected.count(), 1);
    assert.equal(choices[0].current, true);
    const thumbnails = page.locator('[data-avatar-choice] img');
    assert.equal(await thumbnails.count(), 3);
    for (const img of await thumbnails.all()) assert.ok(await width(img) > 0);
    assert.equal(await width(selected.locator('img')), await width(portrait));
    await page.screenshot({ path: join(artifacts, 'avatar-history.png'), animations: 'disabled' });
    return;
  }
  const option = page.locator('[data-avatar-choice]').filter({ hasText: 'PCHX-702' });
  assert.equal(await width(option.locator('img')), 960);
  await option.click();
  const save = page.getByRole('button', { name: '用这一块', exact: true });
  await save.waitFor();
  await page.locator('[data-crop-preview][style]').waitFor();
  assert.equal(await page.locator('[data-crop-base]').count(), 10);
  assert.equal(await page.getByRole('button', { name: '整张使用' }).count(), 0);
  const cell = action === 'avatar-cell';
  if (cell) {
    const response = page.waitForResponse(r => new URL(r.url()).searchParams.get('ref') === 'asset:1:cell4');
    await page.locator('[data-crop-base]').filter({ hasText: '第 5 格' }).click();
    assert.ok((await response).ok());
    await page.locator('[data-crop-preview][style*="cell4"]').waitFor();
  }
  const preview = page.locator('[data-crop-preview]');
  const previewSource = await preview.evaluate(element => getComputedStyle(element).backgroundImage);
  assert.ok(previewSource.includes('/avatar-choice'), previewSource);
  await preview.evaluate(async element => {
    const image = new Image();
    image.src = getComputedStyle(element).backgroundImage.slice(5, -2);
    await image.decode();
    await new Promise(resolve => requestAnimationFrame(resolve));
  });
  await page.screenshot({ path: join(artifacts, cell ? 'avatar-frame.png' : 'avatar-cover.png'), animations: 'disabled' });
  const saved = page.waitForResponse(r => new URL(r.url()).pathname === '/api/avatar-pick'
    && r.request().method() === 'POST');
  await save.click();
  const reply = await saved;
  assert.ok(reply.ok(), await reply.text());
  const post = reply.request().postDataJSON();
  assert.equal(post.version, cell ? '' : choice.version);
  assert.equal(post.ref, cell ? 'asset:1:cell4' : choice.ref);
  assert.equal(post.id, 71);
  const { crop } = post;
  assert.equal(crop.x1 - crop.x0, crop.y1 - crop.y0);
  const result = await reply.json();
  assert.equal(result.ok, true);
  assert.equal(result.width, result.height);
  assert.equal(result.width, crop.x1 - crop.x0);
  await save.waitFor({ state: 'hidden' });
  await page.waitForFunction(expected => {
    const image = document.querySelector<HTMLImageElement>('[data-entity-portrait][data-entity-kind="performer"] img');
    return image && image.complete && image.naturalWidth === expected;
  }, result.width);
  assert.equal(await width(portrait), result.width);
}
