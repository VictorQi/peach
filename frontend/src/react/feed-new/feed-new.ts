/* 人物资料页的新作按实体分别缓存，合集设置改变时统一刷新。
 * 卡片的 HTML 仍由壳拼（`feedRowHtml`）：封面取景与版次字样都是遗留层那一份，取图失败时的兜底链
 * 也直接改节点。连不上图片主机的那条 Note 由 `FeedNewRow` 按 `coverNetwork` 画。 */
import { appSettingsStore } from '@peach/appearance';
import type { CoverState } from '@peach/card-art';
import { api } from '@peach/legacy/core';
import { apiSend } from '../../api';

import { withBackoff } from '../../polling';
import { queryClient } from '../query';
import { invalidateWants } from '../wants/wants';
import type { CastPerson } from '../components/cast-popover';

/** `/api/feeds/discoveries` 的回话：条目与最近一轮取封面断在连接上的部数。 */
export interface FeedDiscoveries { items?: FeedNewItem[]; cover_network?: number; error?: string }

/** 一行里的一部：判有没有、哪几部的封面还在排队（这一行的一键插队只管这几部）。 */
export interface FeedNewItem {
  entry_key?: string;
  id: number; code?: string; has_cover?: boolean; cover_url?: string | null; cover_state?: CoverState | null;
  performers?: string; performer_refs?: CastPerson[];
}

/** 资料页新作那一行取回来的样子：条目与壳拼好的整段 HTML。 */
export interface FeedNew {
  items: FeedNewItem[];
  html: string;
  fetching?: boolean;
  /** 最近一轮取封面断在连接上的部数；这一行全都有封面时记 0，不提示。 */
  coverNetwork?: number;
}

/** 壳拼的一排卡（`feedNewCardHtml`）。 */
export type FeedRowHtml = (data: FeedDiscoveries | null) => string;

/** 有封面还在取时多久重取这一行。一张图取回来要几秒，更密只是重复读到同一份。 */
export const FEED_COVER_POLL_MS = 5000;

/** 有封面还在取时五秒一次，取完就停；读失败按 4、8、16、30 秒退避。 */
export const feedNewInterval = withBackoff<FeedNew>((data) => (data?.fetching ? FEED_COVER_POLL_MS : false));

/** 资料页的新作行按实体 id 分开缓存。 */
export const feedNewKey = (entityId: number) => ['feed-new', entityId] as const;

/** 拉取由定时器做，页面只读已经发现的那些：进这一页顺手发一轮请求，等于把每次刷新都变成对别人
 *  服务器的一次拉取。条目返回后立即显示文字与操作，封面在各自的图片格里继续等待。
 *  一行取几部按设置弹窗「新作显示数量」（`feedLimit`），改了由壳作废资料页的查询重取。 */
export async function fetchFeedNew(entityId: number, rowHtml: FeedRowHtml): Promise<FeedNew> {
  const query = new URLSearchParams({ limit: String(appSettingsStore().value.feedLimit) });
  query.set('entity', String(entityId));
  const data = await api(`/api/feeds/discoveries?${query}`) as FeedDiscoveries;
  if (data.error) throw new Error(data.error);
  const items = data.items || [];
  const html = rowHtml(data);
  const unreachable = Number(data.cover_network) || 0;
  return { items, html, fetching: items.some(item => item.cover_state === 'fetching'),
    coverNetwork: unreachable > 0 && items.some(item => !item.has_cover) ? unreachable : 0 };
}

export const feedNewOptions = (entityId: number, rowHtml: FeedRowHtml) => ({
  queryKey: feedNewKey(entityId),
  queryFn: () => fetchFeedNew(entityId, rowHtml),
  staleTime: Infinity,
  refetchInterval: feedNewInterval,
});

/** 卡片等服务端确认再更新。版本来自用户操作时看到的作品。 */
export async function postFeedAction(feedId: number, action: string, entry?: string): Promise<void> {
  await apiSend('/api/feeds/discovery', { action, ids: [feedId], entries: entry ? { [feedId]: entry } : undefined });
  if (action !== 'read') void invalidateWants();
}

export async function applyFeedBatch(action: string, ids: readonly number[], items?: FeedNewItem[]): Promise<number[]> {
  const original = new Map(items?.map(item => [item.id, item.entry_key]));
  const entries = ids.some(id => original.get(id)) ? Object.fromEntries(ids.map(id => [id, original.get(id)])) : undefined;
  const result = await apiSend<{ changed_ids?: number[] }>('/api/feeds/discovery', { action, ids, entries, only_new: action === 'want' });
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: ['feed-new'] }),
    queryClient.invalidateQueries({ queryKey: ['jav-releases'] }),
    queryClient.invalidateQueries({ queryKey: ['jav-discoveries'] }),
    invalidateWants(),
  ]);
  return result.changed_ids ?? [];
}
