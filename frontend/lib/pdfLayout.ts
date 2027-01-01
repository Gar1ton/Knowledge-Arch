/**
 * PDF 阅读器的版面与缩放计算（纯函数，测试见 tests/frontend/test_pdf_layout.py）。
 *
 * 版面三种：单页；双页（1–2、3–4…）；双页且封面单独一页（1、2–3、4–5…，书和扫描件的对开页要这样才对得上）。
 * 双页只改 CSS grid 的列数与第 1 页所在的列，页面元素的层级不变，切换时不会重新挂载、重新绘制。
 */

export type SpreadMode = "single" | "double" | "cover";
export type Size = { width: number; height: number };

const MIN_SCALE = 0.25;
const MAX_SCALE = 4;
/** 双页之间的缝；上下相邻页之间的距离。 */
export const SPINE_GAP = 6;
export const ROW_GAP = 16;

/** 一格鼠标滚轮约为 100–120；触控板捏合每次只有几个单位，两者手感要分开。 */
const MOUSE_NOTCH = 50;
const NOTCH_RATIO = 1.12;
const PINCH_RATE = 0.01;
const LINE_PIXELS = 33;

export function clampScale(value: number): number {
  return Math.min(MAX_SCALE, Math.max(MIN_SCALE, value));
}

/** 一次滚轮事件应乘的倍数（向上滚 = 放大）。deltaMode 1 表示以「行」计（Firefox）。 */
export function wheelZoomFactor(deltaY: number, deltaMode = 0): number {
  const delta = deltaMode === 1 ? deltaY * LINE_PIXELS : deltaY;
  if (!delta) return 1;
  if (Math.abs(delta) >= MOUSE_NOTCH) return delta < 0 ? NOTCH_RATIO : 1 / NOTCH_RATIO;
  return Math.exp(-delta * PINCH_RATE);
}

/**
 * 适合视口的缩放。单页按宽度；双页要一眼看到整个对开页，取宽、高里较小的一个。
 * `space` 是可用区域（已去掉内边距）。
 */
export function fitScale(space: Size, page: Size, mode: SpreadMode, widthOnly = false): number {
  const pages = mode === "single" ? 1 : 2;
  const byWidth = (Math.max(300, space.width) - (pages - 1) * SPINE_GAP) / (page.width * pages);
  const scale = mode === "single" || widthOnly ? byWidth : Math.min(byWidth, space.height / page.height);
  return Number(clampScale(scale).toFixed(3));
}

/** 这一页所在的那一屏：[起页, 止页]，单页时两者相同。 */
export function spreadOf(page: number, pageCount: number, mode: SpreadMode): [number, number] {
  if (mode === "single" || (mode === "cover" && page === 1)) return [page, page];
  const offset = mode === "cover" ? 1 : 0;
  const first = page - ((page - 1 - offset) % 2);
  return [first, Math.min(first + 1, Math.max(pageCount, first))];
}

/** 上一屏 / 下一屏的起页；到头时返回 null。 */
export function stepSpread(page: number, pageCount: number, mode: SpreadMode, delta: -1 | 1): number | null {
  const [first, last] = spreadOf(page, pageCount, mode);
  const target = delta > 0 ? last + 1 : first - 1;
  return target < 1 || target > pageCount ? null : spreadOf(target, pageCount, mode)[0];
}

/** 页在 grid 里占哪一列：左页靠右、右页靠左，在书脊处相接。 */
export function pageColumn(page: number, mode: SpreadMode): 1 | 2 {
  if (mode === "single") return 1;
  const left = mode === "cover" ? page % 2 === 0 : page % 2 === 1;
  return left ? 1 : 2;
}
