/* feed 域控制器：本域状态与动作，启动由 Application 的生命周期统一安装。 */
import { coverImage, remoteCoverUrl } from './../card-art/markup';
import { feedIdentity } from './../card-art/feed-identity';
import { coverStateHtml } from './../card-art/cover-state';
import { $, api, esc, foldName, icon } from '../core';
import { javTitleHtml } from '../core/jav-title';
import { COVER_FRONT_RATIO } from './../appearance/layout';
import { feedNewSkeletonHtml } from '../feed-new-skeleton';
import { stopAutoScroll, wireAutoScroll, wireHorizontalScroller } from '../ui-kit';
import { preferencesState } from './preferences.js';
import { pushEntityPage } from './entity.js';
import { applicationEffects } from './effects';
import { t } from '../i18n';
export const feedState = { FEED_SKELETON_CARDS: undefined, feedNewSkeletonHtml: undefined, entityShapes: undefined, entityShapesComplete: false, hasEntityShape: undefined, hasEntityPart: undefined, feedNewSkeletonSection: undefined, COSTAR_SKELETON_PEOPLE: undefined, costarSkeletonFoot: undefined, factsSkeleton: undefined, feedRevision: undefined, HERO_WIDE_PX: undefined };

export function feedNewCoverHtml(item){
  if(item.has_cover)return coverImage(item,'big');
  // 还没有封面：说清在等什么、为什么没有，排队的可以当场先取（后台那条队可能被存量补修占着几个小时）。
  if(!item.cover_url||!item.code)return coverStateHtml(item);
  // 官方图经 Peach 代理取，断网或上游失败时换成「封面未取得」占位。
  return coverImage(item,'big').replace(/ src="[^"]*"/,
    ` src="${esc(remoteCoverUrl(item))}" data-panel-prior="1"`)
    .replace('data-drop="self"', `data-drop="initial" data-initial="${esc(t('shell:artworkGap.coverNotFound'))}" data-drop-class="nopic"`);
}

export function feedNewCardHtml(item){
  const label=[(item.performers||item.performer_refs?.length)&&'<span class="feednewcredits peach-react" data-feed-credits></span>',
    item.release_date&&`<time class="feednewdate" datetime="${esc(item.release_date)}">${esc(item.release_date)}</time>`].filter(Boolean)
    .join('');
  const cover=feedNewCoverHtml(item);
  // 番号与标题排在同一个两行的标题块里，和资产卡一样：番号加粗打头，标题接在后面截断。
  const name=item.code||String(item.title||'').trim()||t('shell:feedNew.untitled');
  const heading=item.code
    ?javTitleHtml({is_jav:true,code:item.code,name:item.code,display_title:item.title||''})
    :esc(name);
  const open=item.code
    ?`<a class="feednewopen" data-rectangle-trigger href="/works/${encodeURIComponent(item.code)}" aria-label="${esc(t('shell:feedNew.openDetails', { name }))}"></a>`:'';
  return `<article class="card feednewcard${item.read?' isread':''}" data-feed-id="${item.id}">
    ${open}<span data-media-check aria-hidden="true">${icon('check')}</span><div class="pic" style="--card-ratio:${COVER_FRONT_RATIO}">${cover}
      <div class="hovertools feednewtools">
        <button type="button" data-feed-action="${item.wanted?'unwant':'want'}" aria-pressed="${!!item.wanted}" title="${esc(item.wanted?t('catalog:javWant.remove'):t('catalog:javWant.want'))}" aria-label="${esc(t('shell:feedNew.wantNamed', { name }))}">${icon('star')}</button>
        <button type="button" data-feed-action="ignore" title="${esc(t('shell:feedNew.ignore'))}" aria-label="${esc(t('shell:feedNew.ignoreNamed', { name }))}">${icon('x')}</button>
        <button type="button" data-feed-action="read" title="${esc(t('shell:feedNew.markRead'))}" aria-label="${esc(t('shell:feedNew.markReadNamed', { name }))}">${icon('check')}</button></div></div>
    <div class="meta">${feedIdentity(item)}<div class="mtext"><span class="t">${heading}</span>
      <div class="s mono">${label||(item.title?'':t('shell:feedNew.metadataPending'))}</div></div></div></article>`;
}

export function installEntityShapeBootstrap(){
  const script=document.getElementById('peach-entity-shape');
  if(!script)return;
  try{
    const shape=JSON.parse(script.textContent||'null');
    if(!shape?.id||typeof shape.kind!=='string'||!Array.isArray(shape.names)||!Array.isArray(shape.parts))return;
    feedState.entityShapes=new Map([String(shape.id),...shape.names]
      .map(name=>[`${shape.kind}/${foldName(name)}`,shape.parts]));
  }catch{/* 无效的首屏形状由异步名单处理。 */}
}

export async function loadEntityShapes(){
  const effects=applicationEffects;
  const data=await api('/api/entity/shapes',{signal:effects.signal}).catch(()=>null);
  if(!effects.isActive)return feedState.entityShapes;
  if(data&&!data.error){
    feedState.entityShapesComplete=true;
    feedState.entityShapes=new Map((data.entities||[])
      .flatMap(entity=>[String(entity.id),...entity.names].map(name=>[`${entity.kind}/${foldName(name)}`,entity.parts])));
  }
  return feedState.entityShapes;
}

/* 资料页的新作行：只有这一个人尚未入库的新作，没有「查看全部新作」的出口卡。 */
export function feedRowHtml(data){
  const items=data&&!data.error?(data.items||[]):[];
  return `<div class="feednewrow srow">${items.map(feedNewCardHtml).join('')}</div>`;
}

export function wireFeedNewRow(row){
  if(!row)return;
  wireHorizontalScroller(row,{drag:true,dragIgnore:'[data-rectangle-select] .feednewrow',
    selectionScope:'[data-rectangle-area] .feednewrow'});
  syncFeedRowAutoScroll(row);
}

export function refreshFeedRows(){
  feedState.feedRevision+=1;
  pushEntityPage({feedRevision: feedState.feedRevision});
}

function syncFeedRowAutoScroll(row){
  if(preferencesState.appSettings.feedAutoScroll&&!row.closest('[data-rectangle-select]'))wireAutoScroll(row);
  else stopAutoScroll(row);
}

export function syncFeedAutoScroll(){
  document.querySelectorAll('.feednewrow').forEach(syncFeedRowAutoScroll);
}

/* 开关挪到下一帧写：它一翻，资料卡换栏、页面变高，而整页那条覆盖滚动条正观察着 `<body>`。在尺寸观察
   回调里当场写，`<body>` 这一层浅的变化本轮送不出去，浏览器就报一次 ResizeObserver 循环错误，
   每开一次资料页都进错误上报。 */
let heroWideFrame=0;
export function syncHeroWide([entry]){
  const wide=entry.contentRect.width>=feedState.HERO_WIDE_PX;
  cancelAnimationFrame(heroWideFrame);
  heroWideFrame=requestAnimationFrame(()=>{heroWideFrame=0;$('#index')?.toggleAttribute('data-hero-wide',wide)});
}

export function installFeed13() {
feedState.FEED_SKELETON_CARDS = 8;
feedState.feedNewSkeletonHtml = ()=>feedNewSkeletonHtml(feedState.FEED_SKELETON_CARDS);
feedState.entityShapes = null;
feedState.entityShapesComplete = false;
feedState.hasEntityShape = (kind,name)=>feedState.entityShapesComplete||!!feedState.entityShapes?.has(`${kind}/${foldName(name)}`);
feedState.hasEntityPart = (kind,name,part)=>!!name&&!!feedState.entityShapes?.get(`${kind}/${foldName(name)}`)?.includes(part);
feedState.feedNewSkeletonSection = ()=>`<section class="feednew">${feedState.feedNewSkeletonHtml()}</section>`;
feedState.COSTAR_SKELETON_PEOPLE = 12;
feedState.costarSkeletonFoot = ()=>`<div class="entityfoot" data-entity-foot><div class="relatedpeople" data-related-people>${
  '<button type="button" disabled tabindex="-1"><span class="skeleton" data-hero-ring></span><span class="skeleton" data-hero-costar-name>&#8203;</span></button>'
    .repeat(feedState.COSTAR_SKELETON_PEOPLE)}</div></div>`;
feedState.factsSkeleton = ()=>`<dl class="entityfacts" data-entity-facts>${
  '<dt><span class="skeleton"></span></dt><dd><span class="skeleton"></span></dd>'.repeat(5)}</dl>`;
feedState.feedRevision = 0;
feedState.HERO_WIDE_PX = 900;
applicationEffects.resize(syncHeroWide).observe($('#index'));
}
