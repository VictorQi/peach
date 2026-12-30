import { appSettingsStore } from '@peach/appearance';
import { feedNewKey, fetchFeedNew } from '../../src/react/feed-new/feed-new';
import { act } from 'react';
import { QueryClientProvider } from '@tanstack/react-query';
import { afterEach, expect, it, vi } from 'vitest';

import { queryClient } from '../../src/react/query';
import { click, mountRoot, settle } from './render';
import { FeedNewRow } from '../../src/react/feed-new/feed-new-row';
import { feedIdentity } from '../../src/card-art/feed-identity';
import { wireImageFallbacks } from '../../src/card-art/image-fallback';
import { ImageWithFallback } from '../../src/react/components/image-with-fallback';

afterEach(() => {
  queryClient.clear();
  vi.unstubAllGlobals();
});

it('已选择人物时只请求该人物的新作，卡片文字就绪不等待封面', async () => {
  const fetcher = vi.fn(async (_path: string) => ({
    ok: true, status: 200, json: async () => ({ items: [{ id: 1, has_cover: true }] }),
  }));
  vi.stubGlobal('fetch', fetcher);
  vi.stubGlobal('Image', vi.fn(() => { throw Error('不应预载封面'); }));
  const result = await fetchFeedNew(7, () => '<article>示例作品</article>');
  const params = new URL(fetcher.mock.calls[0]![0], 'http://localhost').searchParams;
  expect(params.get('entity')).toBe('7');
  expect(params.get('limit')).toBe(String(appSettingsStore().value.feedLimit));
  expect(feedNewKey(7)).not.toEqual(feedNewKey(8));
  expect(result.html).toContain('示例作品');
  expect(Image).not.toHaveBeenCalled();
});

it('人物新作读取出错时保留错误，不能显示为空列表', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ error: '读取未完成' }) })));
  await expect(fetchFeedNew(7, () => '')).rejects.toThrow('读取未完成');
});

it('新作来源共演头像加载失败后显示首字并可卸载', async () => {
  vi.stubGlobal('IntersectionObserver', undefined);
  const fetcher = vi.fn(async (_url: string) => ({ ok: true, status: 200, json: async () => ({ ok: true }) }));
  vi.stubGlobal('fetch', fetcher);
  const host = document.createElement('section');
  document.body.append(host);
  const html = `<div class="feednewrow"><article data-feed-id="1">${feedIdentity({ code: 'EXM-001', performer_refs: [
    { name: '甲', source_actor_id: 'A', source_avatar: true },
    { name: '乙', source_actor_id: 'B', source_avatar: true }] })}<button data-feed-action="ignore">忽略</button></article></div>`;
  const mounted = await mountRoot(<QueryClientProvider client={queryClient}><FeedNewRow host={host} feedNew={{ items: [{ id: 1 }], html }}
    wire={() => {}} act={async () => {}} /></QueryClientProvider>);
  await settle();
  const avatars = [...mounted.host.querySelectorAll<HTMLImageElement>('.mav img')].map((img) => img.getAttribute('src')).sort();
  expect(avatars).toEqual(['/jav-image?code=EXM-001&image=actor%3AA', '/jav-image?code=EXM-001&image=actor%3AB']);
  expect(fetcher).not.toHaveBeenCalled();
  wireImageFallbacks(mounted.host);
  const failed = mounted.host.querySelector<HTMLImageElement>('.mav img[src$="actor%3AA"]')!;
  const face = failed.parentElement!;
  await act(async () => { failed.dispatchEvent(new Event('error')) });
  expect(face.querySelector('img')).toBeNull();
  expect(face.querySelector('[data-source-initial]')?.textContent).toBe('甲');
  await mounted.unmount();
  expect(mounted.host.querySelector('[data-feed-id]')).toBeNull();
});

it('托管图片依次尝试备用地址，来源更新后可重新显示', async () => {
  const mounted = await mountRoot(<ImageWithFallback src="/primary" fallbacks={['/backup']} alt="" />);
  const image = () => mounted.host.querySelector('img');
  const fail = () => act(async () => { image()!.dispatchEvent(new Event('error')) });
  await fail();
  expect(image()?.getAttribute('src')).toBe('/backup');
  await fail();
  expect(image()).toBeNull();
  await mounted.rerender(<ImageWithFallback src="/new-primary" alt="" />);
  expect(image()?.getAttribute('src')).toBe('/new-primary');
});

it('新作右键识别想要开关和已读状态，打开菜单不执行写入', async () => {
  const host = document.createElement('section');
  document.body.append(host);
  const write = vi.fn().mockResolvedValue(undefined);
  const html = '<div class="feednewrow"><article data-feed-id="1" class="isread"><button data-feed-action="unwant">取消想要</button><button data-feed-action="read">已看过</button><button data-feed-action="ignore">忽略</button></article></div>';
  const mounted = await mountRoot(<FeedNewRow host={host} feedNew={{items:[{id:1}],html}} wire={() => {}} act={write} />);
  await act(async () => { mounted.host.querySelector('[data-feed-id]')!.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true })) });
  const menu = document.querySelector('[role="menu"]')!;
  expect(menu.textContent).toContain('取消想要');
  expect(write).not.toHaveBeenCalled();
  const read = [...menu.querySelectorAll('[role="menuitem"]')].find(node => node.textContent === '标为已看过');
  expect(read?.getAttribute('aria-disabled')).toBe('true');
});

it('服务端拒绝时保留原卡片，重复按键只提交一次并携带当前身份', async () => {
  const host = document.createElement('section');
  document.body.append(host);
  const html = '<div class="feednewrow"><article data-feed-id="7"><button data-feed-action="want" aria-pressed="false">想要</button></article></div>';
  const key = 'd'.repeat(64);
  let refuse!: (error: Error) => void;
  const waiting = new Promise<void>((_resolve, reject) => { refuse = reject });
  const write = vi.fn().mockReturnValueOnce(waiting).mockResolvedValue(undefined);
  const mounted = await mountRoot(<FeedNewRow host={host} feedNew={{ items: [{ id: 7, entry_key: key }], html }} wire={() => {}} act={write} />);
  const button = mounted.host.querySelector<HTMLButtonElement>('[data-feed-action]')!;
  await click(button);
  await click(button);
  expect(write).toHaveBeenCalledTimes(1);
  expect(write).toHaveBeenCalledWith(7, 'want', key);
  expect(button.dataset.feedAction).toBe('want');
  await act(async () => { refuse(new Error('这条新作已变化')) });
  expect(mounted.host.querySelector('[role="alert"]')?.textContent).toBeTruthy();
  expect(mounted.host.querySelector('[data-feed-id]')?.hasAttribute('aria-busy')).toBe(false);
  expect(mounted.host.querySelector('[data-feed-action]')).toBe(button);
  expect(button.getAttribute('aria-pressed')).toBe('false');
  expect(button.dataset.feedAction).toBe('want');
  await click(button);
  expect(write).toHaveBeenCalledTimes(2);
  expect(button.getAttribute('aria-pressed')).toBe('true');
  expect(mounted.host.querySelector('[role="alert"]')).toBeNull();
});

it('新作加入与取消想要均单击执行，取消后可重新加入', async () => {
  const host = document.createElement('section');
  document.body.append(host);
  const write = vi.fn().mockResolvedValue(undefined);
  const html = '<div class="feednewrow"><article data-feed-id="1"><button data-feed-action="want">想要</button></article></div>';
  const mounted = await mountRoot(<FeedNewRow host={host} feedNew={{items:[{id:1}],html}} wire={() => {}} act={write} />);
  const button = mounted.host.querySelector<HTMLButtonElement>('[data-feed-action]')!;
  await click(button);
  expect(write).toHaveBeenLastCalledWith(1, 'want');
  expect(button.dataset.feedAction).toBe('unwant');
  await click(button);
  expect(write).toHaveBeenCalledTimes(2);
  expect(write).toHaveBeenLastCalledWith(1, 'unwant');
  expect(button.dataset.feedAction).toBe('want');
  await click(button);
  expect(write).toHaveBeenCalledTimes(3);
  expect(write).toHaveBeenLastCalledWith(1, 'want');
});
