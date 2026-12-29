import { expect, it, vi } from 'vitest';
import { AIPromptEditor } from '../../src/react/settings/ai-prompt-settings';
import { mountRoot } from './render';

it('提示词在内容加载后立即接管滚动，重画不重复挂载，离开时释放', async () => {
  const render = (limit?: number, value = '提示内容\n'.repeat(10)) => (
    <AIPromptEditor scope="system" busy={false} divided readOnly={false}
      prompt={{ value, limit, dirty: false, resettable: false, error: null, save: vi.fn(), onChange: vi.fn() }} />
  );
  const { host, rerender, unmount } = await mountRoot(render());
  expect(host.querySelector('textarea')).toBeNull();
  await rerender(render(1000));
  const field = host.querySelector('textarea')!;
  expect(field.dataset.overlayScrollbar).toBe('true');
  const tracks = () => [...field.parentElement!.querySelectorAll('[data-overlay-scrollbar-axis]')];
  const before = tracks();
  expect(before).toHaveLength(2);
  await rerender(render(1000, '更新内容'));
  expect(tracks()).toEqual(before);
  await unmount();
  expect(field.dataset.overlayScrollbar).toBeUndefined();
  expect(before.every(track => !track.isConnected)).toBe(true);
});
