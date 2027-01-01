"use client";
import React, { useEffect, useRef, useState } from "react";
import type { PdfItemRange } from "@/lib/pdfSearch";
import type { PdfRenderQueue } from "@/lib/pdfRenderQueue";
import styles from "./PdfPage.module.css";

/** pdf.js 的最小类型面：只声明本阅读器用到的部分（pdfjs-dist 动态 import，不直接引其类型）。 */
export type PdfViewport = {
  width: number;
  height: number;
  scale: number;
  rotation: number;
  rawDims: { pageWidth: number; pageHeight: number; pageX: number; pageY: number };
};

export type PdfTextContent = { items: Array<{ str?: string; hasEOL?: boolean }> };

export type PdfPage = {
  getViewport: (options: { scale: number }) => PdfViewport;
  getTextContent: () => Promise<PdfTextContent>;
  render: (context: {
    canvasContext: CanvasRenderingContext2D;
    viewport: PdfViewport;
    transform?: number[];
  }) => { promise: Promise<void>; cancel: () => void };
};

export type PdfDocument = {
  numPages: number;
  getPage: (pageNumber: number) => Promise<PdfPage>;
  destroy?: () => Promise<void>;
};

type TextLayerInstance = {
  render: () => Promise<unknown>;
  cancel: () => void;
  textDivs: HTMLElement[];
  textContentItemsStr: string[];
};

export type TextLayerCtor = new (options: {
  textContentSource: PdfTextContent;
  container: HTMLElement;
  viewport: PdfViewport;
}) => TextLayerInstance;

const CANCELLED_ERRORS = new Set(["RenderingCancelledException", "AbortException"]);
/** 限制高分屏 Canvas 像素倍率上限，避免 Windows 缩放/高 DPI 屏下显存与绘制耗时成倍膨胀。 */
const MAX_DEVICE_PIXEL_RATIO = 2;
/** 单页画布的像素上限（约 64 MB）；放得很大时降低倍率，宁可略糊也不占满显存。 */
const MAX_CANVAS_PIXELS = 2 ** 24;

/** 本页要高亮的区间；current 为当前查找命中（滚动到它并加深颜色）；cite 为引用定位（另一种颜色，不参与查找滚动）。 */
export type PageHighlight = { ranges: PdfItemRange[]; current: boolean; cite?: boolean };

/** 引用定位：本页要画的图框（PDF 坐标，点，左上原点）与滚动令牌（每次新跳转变化一次，同一令牌只滚一次）。 */
export type PageCite = { token: number; box?: number[] | null; scroll: boolean };

/** 把高亮区间包进文本项：先还原原文，再按区间切成「前 / 命中 / 后」。 */
function applyHighlights(layer: TextLayerInstance, highlights: PageHighlight[]): HTMLElement | null {
  layer.textDivs.forEach((div, index) => {
    if (div.childElementCount > 0) div.textContent = layer.textContentItemsStr[index] ?? "";
  });
  const byItem = new Map<number, Array<{ start: number; end: number; current: boolean; cite: boolean }>>();
  highlights.forEach(({ ranges, current, cite }) => {
    ranges.forEach(({ item, start, end }) => {
      const list = byItem.get(item) ?? [];
      list.push({ start, end, current, cite: Boolean(cite) });
      byItem.set(item, list);
    });
  });
  let currentEl: HTMLElement | null = null;
  byItem.forEach((list, item) => {
    const div = layer.textDivs[item];
    const text = layer.textContentItemsStr[item];
    if (!div || text == null) return;
    list.sort((a, b) => a.start - b.start);
    div.textContent = "";
    let cursor = 0;
    list.forEach(({ start, end, current, cite }) => {
      if (start < cursor) return; // 重叠的命中只画第一段
      if (start > cursor) div.append(document.createTextNode(text.slice(cursor, start)));
      const mark = document.createElement("span");
      mark.className = cite ? styles.cite : current ? `${styles.hit} ${styles.hitCurrent}` : styles.hit;
      mark.textContent = text.slice(start, end);
      div.append(mark);
      if (current && !currentEl) currentEl = mark;
      cursor = end;
    });
    if (cursor < text.length) div.append(document.createTextNode(text.slice(cursor)));
  });
  return currentEl;
}

/** 让出一帧，确保刚画好的 Canvas 先上屏，再在下一帧构建透明文字层 DOM。 */
function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    requestAnimationFrame(() => resolve());
  });
}

/**
 * 单页：canvas 画面 + 延迟构建的透明文字层（可选中文字、承载查找高亮）。
 * 仅在进入视口缓冲区时挂载，离开缓冲区卸载时主动归零 Canvas 尺寸释放显存。
 */
export const PdfPageView = React.memo(function PdfPageView({
  pdf,
  pageNumber,
  scale,
  liveScale,
  textLayerCtor,
  highlights,
  cite,
  renderQueue,
  getPriority,
  getTextContent,
  onPageSize,
}: {
  pdf: PdfDocument;
  pageNumber: number;
  /** 画布绘制用的倍数。 */
  scale: number;
  /** 当前显示的倍数：缩放进行中先于 scale 变化，画好的内容整体拉伸到这个大小。 */
  liveScale: number;
  textLayerCtor: TextLayerCtor | null;
  highlights: PageHighlight[];
  cite?: PageCite | null;
  renderQueue: PdfRenderQueue;
  getPriority: (pageNumber: number) => number;
  getTextContent?: (pageNumber: number, page: PdfPage) => Promise<PdfTextContent>;
  onPageSize?: (pageNumber: number, width: number, height: number) => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const textRef = useRef<HTMLDivElement | null>(null);
  const layerRef = useRef<TextLayerInstance | null>(null);
  const [rendering, setRendering] = useState(true);
  const [layerVersion, setLayerVersion] = useState(0);
  const boxRef = useRef<HTMLDivElement | null>(null);
  const scrolledTokenRef = useRef<number | null>(null);
  const scrolledHighlightsRef = useRef<PageHighlight[] | null>(null);
  const drawnRef = useRef(false);
  /** 画布上现有画面的倍数与尺寸；内容都按它排，再整体拉伸到 liveScale，画面与文字层始终对齐。 */
  const [drawn, setDrawn] = useState<{ scale: number; width: number; height: number } | null>(null);

  // 离开视口卸载时主动归零 Canvas 位图，立刻回收 GPU / 内存缓冲。
  useEffect(() => {
    const canvas = canvasRef.current;
    return () => {
      if (canvas) {
        canvas.width = 0;
        canvas.height = 0;
      }
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    let renderTask: { promise: Promise<void>; cancel: () => void } | null = null;
    let textLayer: TextLayerInstance | null = null;

    const cancelQueued = renderQueue.schedule(
      () => getPriority(pageNumber),
      async () => {
        if (cancelled) return;
        if (!drawnRef.current) setRendering(true);
        try {
          const page = await pdf.getPage(pageNumber);
          if (cancelled) return;
          if (onPageSize) {
            const natural = page.getViewport({ scale: 1 });
            onPageSize(pageNumber, natural.width, natural.height);
          }
          const viewport = page.getViewport({ scale });
          const canvas = canvasRef.current;
          if (!canvas) return;
          const width = Math.floor(viewport.width);
          const height = Math.floor(viewport.height);
          const ratio = Math.min(
            window.devicePixelRatio || 1, MAX_DEVICE_PIXEL_RATIO, Math.sqrt(MAX_CANVAS_PIXELS / (width * height)),
          );
          // 已有画面时画到另一张画布上，画完再换上去：改画布尺寸会清空它，直接重画会闪一下白。
          const target = drawnRef.current ? document.createElement("canvas") : canvas;
          const context = target.getContext("2d", { alpha: false });
          if (!context) return;
          target.width = Math.floor(viewport.width * ratio);
          target.height = Math.floor(viewport.height * ratio);
          if (target === canvas) setDrawn({ scale, width, height });
          // pdfjs v6 会从 canvasContext 反推 canvas 并重新 getContext，预设的 context 变换会被忽略；
          // 设备像素比通过 render 的 transform 参数传入才能在高 DPR 屏正确缩放。
          renderTask = page.render({
            canvasContext: context,
            viewport,
            transform: ratio !== 1 ? [ratio, 0, 0, ratio, 0, 0] : undefined,
          });
          await renderTask.promise;
          if (cancelled) return;
          if (target !== canvas) {
            canvas.width = target.width;
            canvas.height = target.height;
            canvas.getContext("2d", { alpha: false })?.drawImage(target, 0, 0);
            target.width = 0;
            target.height = 0;
            setDrawn({ scale, width, height });
          }
          drawnRef.current = true;
          // 画面先上屏，不等文字层 DOM 建完才摘掉遮罩。
          setRendering(false);

          const container = textRef.current;
          if (!textLayerCtor || !container) return;
          await nextFrame();
          if (cancelled) return;
          const textContent = getTextContent
            ? await getTextContent(pageNumber, page)
            : await page.getTextContent();
          if (cancelled) return;
          container.replaceChildren();
          if (!textContent.items.length) {
            layerRef.current = null;
            return;
          }
          textLayer = new textLayerCtor({ textContentSource: textContent, container, viewport });
          await textLayer.render();
          if (!cancelled) {
            layerRef.current = textLayer;
            setLayerVersion((value) => value + 1);
          }
        } catch (err) {
          // 缩放 / 离开视口 / 切换文档时的取消属正常，其余错误打印出来便于排障。
          if (err instanceof Error && !CANCELLED_ERRORS.has(err.name)) {
            console.error(`PDF page ${pageNumber} render failed:`, err);
          }
        } finally {
          if (!cancelled) setRendering(false);
        }
      },
    );

    return () => {
      cancelled = true;
      cancelQueued();
      renderTask?.cancel();
      textLayer?.cancel();
      layerRef.current = null;
    };
  }, [pdf, pageNumber, scale, textLayerCtor, renderQueue, getPriority, getTextContent, onPageSize]);

  useEffect(() => {
    const layer = layerRef.current;
    if (!layer) return;
    const current = applyHighlights(layer, highlights);
    // 同一组命中只滚一次：缩放后文字层重建，不能把正在看的地方拽走。
    if (scrolledHighlightsRef.current === highlights) return;
    scrolledHighlightsRef.current = highlights;
    current?.scrollIntoView({ block: "center", inline: "nearest" });
  }, [highlights, layerVersion]);

  // 引用定位：文字层（或图框）就绪后滚到第一处，每个令牌只滚一次，之后缩放、查找都不再抢滚动。
  useEffect(() => {
    if (!cite?.scroll || scrolledTokenRef.current === cite.token) return;
    const target = cite.box
      ? boxRef.current
      : textRef.current?.querySelector<HTMLElement>(`.${styles.cite}`) ?? null;
    if (!target || (!cite.box && !layerRef.current)) return;
    scrolledTokenRef.current = cite.token;
    target.scrollIntoView({ block: "center", inline: "nearest", behavior: "smooth" });
  }, [cite, layerVersion, highlights]);

  const contentScale = drawn?.scale ?? scale;
  return (
    <>
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          width: drawn?.width,
          height: drawn?.height,
          transform: liveScale === contentScale ? undefined : `scale(${liveScale / contentScale})`,
          transformOrigin: "0 0",
        }}
      >
        <canvas ref={canvasRef} style={{ display: "block", width: "100%", height: "100%" }} />
        <div
          ref={textRef}
          className={styles.textLayer}
          style={{
            ["--scale-round-x" as string]: "1px",
            ["--scale-round-y" as string]: "1px",
            ["--total-scale-factor" as string]: contentScale,
          }}
        />
        {cite?.box && cite.box.length === 4 && (
          <div
            key={cite.token}
            ref={boxRef}
            className={styles.citeBox}
            style={{
              left: cite.box[0] * contentScale,
              top: cite.box[1] * contentScale,
              width: (cite.box[2] - cite.box[0]) * contentScale,
              height: (cite.box[3] - cite.box[1]) * contentScale,
            }}
          />
        )}
      </div>
      {rendering && (
        <div
          style={{
            position: "absolute",
            inset: 0,
            zIndex: 2,
            display: "grid",
            placeItems: "center",
            background: "rgba(255,255,255,.5)",
            fontSize: 11,
            color: "var(--fg-subtle)",
          }}
        >
          Rendering
        </div>
      )}
    </>
  );
});
