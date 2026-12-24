/* 吸顶的那块玻璃是不是已经贴到了顶栏下沿。贴住了就在元素上标 `data-stuck`，样式表按它换成
 * 抬起来那一档影（`../styles.css` 的 `[data-filter-glass][data-stuck]`）。
 *
 * 判据照壳的 `updateStickySurfaces`：页面滚过了、元素上沿到了它自己 `top` 那条线。`top` 只在挂载
 * 与改尺寸时读一次（它由断点与 CSS 变量决定，不随滚动变），滚动与外层一起合到一帧里只量上沿；
 * 只有吸顶状态真的翻了才写属性。每帧都写一次同名属性会持续弄脏样式：贴住之后每一帧滚动都要
 * 重算整块浮层的样式，页面上的长列表跟着掉帧。 */
import { useEffect, type RefObject } from 'react';

export function useStuck(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    let frame = 0;
    let top = NaN;
    let stuck = false;
    const measureTop = () => { top = parseFloat(getComputedStyle(element).top); };
    const measure = () => {
      frame = 0;
      const next = window.scrollY > 0 && Number.isFinite(top)
        && element.getBoundingClientRect().top <= top + 1;
      if (next === stuck && element.hasAttribute('data-stuck') === next) return;
      stuck = next;
      element.toggleAttribute('data-stuck', stuck);
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(measure); };
    const resize = () => { measureTop(); schedule(); };
    measureTop();
    measure();
    addEventListener('scroll', schedule, { passive: true });
    addEventListener('resize', resize);
    return () => {
      cancelAnimationFrame(frame);
      removeEventListener('scroll', schedule);
      removeEventListener('resize', resize);
    };
  }, [ref]);
}
