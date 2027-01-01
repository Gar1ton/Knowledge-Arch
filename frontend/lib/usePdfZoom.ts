"use client";
/**
 * PDF 阅读器的缩放：以某个屏幕点为中心（滚轮时是光标，按钮时是视口中央），那一点下的内容不动。
 *
 * `scale` 每帧跟手；`renderScale` 是画布实际绘制用的倍数，停下来才跟上——中间这段先把已画好的页面拉伸显示，
 * 不然每滚一格都要重画好几页，画面会一直闪。
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { clampScale, wheelZoomFactor } from "./pdfLayout";

const SETTLE_MS = 160;

/** 缩放前记下的锚点：哪一页、页内的相对位置、应停在的屏幕坐标。 */
type Anchor = { page: HTMLElement; fx: number; fy: number; x: number; y: number };

function pageAt(viewport: HTMLElement, x: number, y: number): HTMLElement | null {
  let best: HTMLElement | null = null;
  let bestDistance = Infinity;
  for (const el of viewport.querySelectorAll<HTMLElement>("[data-page]")) {
    const r = el.getBoundingClientRect();
    const dx = Math.max(r.left - x, 0, x - r.right);
    const dy = Math.max(r.top - y, 0, y - r.bottom);
    const distance = dx * dx + dy * dy;
    if (distance < bestDistance) {
      best = el;
      bestDistance = distance;
    }
    if (distance === 0 || (best && r.top - y > viewport.clientHeight)) break;
  }
  return best;
}

/** remountKey：视口元素会被换掉时（进出全屏）跟着变，滚轮监听才会挂到新元素上。 */
export function usePdfZoom(viewportRef: React.RefObject<HTMLDivElement | null>, remountKey: unknown) {
  const [scale, setScaleState] = useState(1);
  const [renderScale, setRenderScale] = useState(1);
  const scaleRef = useRef(1);
  const anchorRef = useRef<Anchor | null>(null);
  const settleRef = useRef<number | undefined>(undefined);

  /** 直接设定（打开文档、适合窗口）：不保持锚点，立即按新倍数绘制。 */
  const resetScale = useCallback((next: number) => {
    window.clearTimeout(settleRef.current);
    scaleRef.current = clampScale(next);
    setScaleState(scaleRef.current);
    setRenderScale(scaleRef.current);
  }, []);

  const zoomBy = useCallback(
    (factor: number, at?: { x: number; y: number }) => {
      const viewport = viewportRef.current;
      const next = clampScale(scaleRef.current * factor);
      if (!viewport || next === scaleRef.current) return;
      const box = viewport.getBoundingClientRect();
      const x = at?.x ?? box.left + viewport.clientWidth / 2;
      const y = at?.y ?? box.top + viewport.clientHeight / 2;
      const page = pageAt(viewport, x, y);
      if (page) {
        const r = page.getBoundingClientRect();
        anchorRef.current = { page, fx: (x - r.left) / r.width, fy: (y - r.top) / r.height, x, y };
      }
      scaleRef.current = next;
      setScaleState(next);
      window.clearTimeout(settleRef.current);
      settleRef.current = window.setTimeout(() => setRenderScale(scaleRef.current), SETTLE_MS);
    },
    [viewportRef],
  );

  // 新尺寸排好版、还没上屏时把锚点移回原处，这一帧就不会跳。
  useLayoutEffect(() => {
    const anchor = anchorRef.current;
    const viewport = viewportRef.current;
    anchorRef.current = null;
    if (!anchor || !viewport) return;
    const r = anchor.page.getBoundingClientRect();
    viewport.scrollLeft += r.left + anchor.fx * r.width - anchor.x;
    viewport.scrollTop += r.top + anchor.fy * r.height - anchor.y;
  }, [scale, viewportRef]);

  // Ctrl/⌘ + 滚轮，以及触控板捏合（浏览器把它报告为带 ctrlKey 的滚轮）。要拦下默认的整页缩放，所以不能用
  // React 的 onWheel（被动监听）。同一帧内的多次事件合并成一次。
  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    let frame = 0;
    let factor = 1;
    let at = { x: 0, y: 0 };
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      factor *= wheelZoomFactor(e.deltaY, e.deltaMode);
      at = { x: e.clientX, y: e.clientY };
      frame ||= requestAnimationFrame(() => {
        const f = factor;
        frame = 0;
        factor = 1;
        zoomBy(f, at);
      });
    };
    viewport.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      viewport.removeEventListener("wheel", onWheel);
      cancelAnimationFrame(frame);
    };
  }, [viewportRef, remountKey, zoomBy]);

  useEffect(() => () => window.clearTimeout(settleRef.current), []);

  return { scale, renderScale, zoomBy, resetScale };
}
