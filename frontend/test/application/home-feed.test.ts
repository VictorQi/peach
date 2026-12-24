import { afterEach, expect, it, vi } from 'vitest';
import { feedState, installFeed13, loadEntityShapes } from '../../src/application/feed.js';

const request = vi.hoisted(() => vi.fn());
vi.mock('../../src/core', () => ({
  $: (selector: string) => document.querySelector(selector),
  api: request, foldName: (name: string) => name.toLowerCase(), esc: String, icon: String,
}));
vi.mock('../../src/application/effects', () => ({
  applicationEffects: { isActive: true, resize: () => ({ observe: vi.fn() }) },
}));
vi.mock('../../src/application/entity.js', () => ({ pushEntityPage: vi.fn() }));
vi.mock('../../src/application/preferences.js', () => ({ preferencesState: { appSettings: {} } }));

afterEach(() => {
  localStorage.removeItem('peach.home-feed.v1');
  request.mockReset();
});

for (const old of [null, '0', '1', '', 'true', 'false', '未知', '1'.repeat(256)]) {
  it(`首页存在旧提示 ${old?.slice(0, 8) ?? '未设置'}，资料形状到达后按人物取行且不改写首页缓存`, async () => {
    installFeed13();
    if (old !== null) localStorage.setItem('peach.home-feed.v1', old);
    request.mockResolvedValueOnce({
      home: { feed: old !== '1' },
      entities: [{ id: 101, kind: 'performer', names: ['Demo'], parts: ['feed'] }],
    });
    await loadEntityShapes();
    expect(feedState.hasEntityPart('performer', 'demo', 'feed')).toBe(true);
    expect(feedState.hasEntityPart('performer', '101', 'feed')).toBe(true);
    expect(feedState.hasEntityPart('performer', '其他', 'feed')).toBe(false);
    expect(localStorage.getItem('peach.home-feed.v1')).toBe(old);
  });
}
