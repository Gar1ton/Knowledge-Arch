import React, { useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { DependencyStatus, PipelineStage } from "@/lib/api";
import type { FlowConfigSnapshot, QuickConfigUpdate } from "./QuickConfigPanel";
import type { Provider, ProviderPreset, SettingItem } from "@/lib/settingsApi";
import type { Lang, TFunc } from "@/lib/i18n";
import { FitIcon, MinusIcon, PlusIcon } from "./Icons";
import { EDGES, effectiveStages, GRID, isFlowStageId, STAGE_HOME, type FlowStageId, type FlowStageStatus } from "./model";
import { FlowNode } from "./FlowNode";
import { FLOW_FOCUS_EVENT } from "@/lib/tour";

/** 首次使用引导聚焦节点时的最小缩放，节点太小看不清。 */
const FOCUS_MIN_SCALE = 0.75;
/** 页头快捷按钮聚焦节点时的最小缩放：要直接在节点里改设置，字要看得清。 */
const JUMP_MIN_SCALE = 0.9;
/** 节点比视口高时顶部对齐，离视口上沿留这么多。 */
const JUMP_TOP_GAP = 24;
const GLIDE_MS = 380;

type Rect = { x: number; y: number; w: number; h: number };
type Geo = { rects: Partial<Record<FlowStageId, Rect>> | null; w: number; h: number };
type View = { s: number; x: number; y: number };
type PanState = { sx: number; sy: number; ox: number; oy: number } | null;
/** 页面经 handleRef 调用：页头快捷按钮让画布滑到节点并选中它。 */
export type FlowDiagramHandle = { focusNode: (id: FlowStageId) => void };

function easeOutCubic(t: number): number {
  return 1 - (1 - t) ** 3;
}

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches === true;
}

type Connector = {
  d: string;
  status: FlowStageStatus;
  dashed: boolean;
  optional: boolean;
  live: boolean;
  label?: string;
  mid: { x: number; y: number };
};

type Handle = { x: number; y: number; status: FlowStageStatus; optional?: boolean };

function connectorStatus(from: PipelineStage, to: PipelineStage): FlowStageStatus {
  if (from.status === "off" || to.status === "off") return "off";
  if (from.status === "ready" && to.status === "ready") return "ready";
  return "degraded";
}

function sameGeo(a: Geo, b: Geo): boolean {
  return a.w === b.w && a.h === b.h && JSON.stringify(a.rects) === JSON.stringify(b.rects);
}

function clampScale(scale: number): number {
  return Math.min(1.5, Math.max(0.4, scale));
}

function snapScale(scale: number): number {
  return Math.round(scale * 100) / 100;
}

function snapCoord(value: number): number {
  return Math.round(value);
}

function Connectors({ conns, width, height }: { conns: Connector[]; width: number; height: number }) {
  return (
    <svg className="flow-connectors" width={width} height={height} aria-hidden="true">
      {conns.map((conn, index) => (
        <g key={`${conn.d}-${index}`} className={`flow-conn-group ${conn.status} ${conn.dashed ? "is-dashed" : ""} ${conn.optional ? "is-optional" : ""}`}>
          <path d={conn.d} className="flow-conn-base" />
          {conn.live && <path d={conn.d} className="flow-conn-live" />}
        </g>
      ))}
    </svg>
  );
}

export function FlowDiagram({
  stages,
  dependencies,
  lang,
  t,
  savingId,
  installingKey,
  justActivatedId,
  rebuildingIndex,
  restartPendingIds,
  config,
  settingsItems,
  providers,
  presets,
  onNotify,
  onSwitch,
  onQuickConfigSave,
  onRefresh,
  onInstall,
  onRebuildIndex,
  onRestartService,
  restarting,
  onClearMilvusLock,
  clearingMilvusLock,
  onEditingChange,
  onClose,
  handleRef,
  onSelectedChange,
}: {
  stages: PipelineStage[];
  dependencies: DependencyStatus[];
  lang: Lang;
  t: TFunc;
  savingId: string | null;
  installingKey: string | null;
  justActivatedId: string | null;
  rebuildingIndex: boolean;
  restartPendingIds: Set<string>;
  config: FlowConfigSnapshot;
  settingsItems: SettingItem[];
  providers: Provider[];
  presets: ProviderPreset[];
  onNotify: (message: string, kind: "ok" | "error" | "info") => void;
  onEditingChange?: (stageId: string, editing: boolean) => void;
  onSwitch: (stage: PipelineStage, value: string) => void;
  onQuickConfigSave: (stageId: FlowStageId, updates: QuickConfigUpdate[]) => void;
  onRefresh?: () => Promise<void>;
  onInstall: (dep: DependencyStatus) => void;
  onRebuildIndex: () => void;
  onRestartService?: () => void;
  restarting?: boolean;
  onClearMilvusLock?: () => void;
  clearingMilvusLock?: boolean;
  onClose?: () => void;
  handleRef?: React.Ref<FlowDiagramHandle>;
  onSelectedChange?: (id: string | null) => void;
}) {
  // 状态级联与页头快捷按钮共用 `effectiveStages`，两处颜色保持一致。
  const knownStages = useMemo(() => effectiveStages(stages), [stages]);
  const depMap = useMemo(() => new Map(dependencies.map((dep) => [dep.key, dep])), [dependencies]);
  const stageById = useMemo(() => new Map(knownStages.map((stage) => [stage.id as FlowStageId, stage])), [knownStages]);

  const viewportRef = useRef<HTMLDivElement | null>(null);
  const gridRef = useRef<HTMLDivElement | null>(null);
  const nodeRefs = useRef<Partial<Record<FlowStageId, HTMLDivElement | null>>>({});
  const pan = useRef<PanState>(null);
  const fitted = useRef(false);

  const [geo, setGeo] = useState<Geo>({ rects: null, w: 0, h: 0 });
  const [view, setView] = useState<View>({ s: 1, x: 0, y: 0 });
  const [viewReady, setViewReady] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  // 选中变化报给页面，页头对应的快捷按钮随之高亮。
  useEffect(() => {
    onSelectedChange?.(selectedId);
  }, [selectedId, onSelectedChange]);

  // 滑动动画：逐帧直接写 DOM（不经 state，避免整张图每帧重渲染），结束时把终点交给 state。
  // 动画期间 view state 不变，React 不会改写这两个元素的 style。
  const worldRef = useRef<HTMLDivElement | null>(null);
  const zoomRef = useRef<HTMLDivElement | null>(null);
  const bgRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef(view);
  const glide = useRef<{ raf: number; live: View } | null>(null);
  useEffect(() => {
    viewRef.current = view;
  }, [view]);
  useEffect(() => () => {
    if (glide.current) cancelAnimationFrame(glide.current.raf);
  }, []);

  const paint = useCallback((v: View) => {
    const world = worldRef.current;
    const zoomLayer = zoomRef.current;
    const bg = bgRef.current;
    if (world) world.style.transform = `translate3d(${v.x}px, ${v.y}px, 0)`;
    if (zoomLayer) zoomLayer.style.zoom = String(v.s);
    if (bg) {
      bg.style.backgroundSize = `${26 * v.s}px ${26 * v.s}px`;
      bg.style.backgroundPosition = `${v.x}px ${v.y}px`;
    }
  }, []);

  /** 中途停下滑动（用户开始拖动 / 缩放）：把画到一半的视图交还给 state 并返回；没在滑动时返回 null。 */
  const stopGlide = useCallback((): View | null => {
    const current = glide.current;
    if (!current) return null;
    cancelAnimationFrame(current.raf);
    glide.current = null;
    viewRef.current = current.live;
    setView(current.live);
    return current.live;
  }, []);

  const glideTo = useCallback((target: View) => {
    stopGlide();
    if (prefersReducedMotion()) {
      setView(target);
      return;
    }
    const from = viewRef.current;
    const start = performance.now();
    const step = (now: number) => {
      const k = easeOutCubic(Math.min(1, (now - start) / GLIDE_MS));
      if (k >= 1) {
        // 先画终点：终点某项与上次渲染相同（如缩放不变）时 React 不会重写它，DOM 会停在倒数第二帧。
        paint(target);
        glide.current = null;
        setView(target);
        return;
      }
      const live = {
        s: from.s + (target.s - from.s) * k,
        x: from.x + (target.x - from.x) * k,
        y: from.y + (target.y - from.y) * k,
      };
      paint(live);
      glide.current = { raf: requestAnimationFrame(step), live };
    };
    glide.current = { raf: requestAnimationFrame(step), live: from };
  }, [paint, stopGlide]);

  const measure = useCallback(() => {
    const grid = gridRef.current;
    if (!grid) return;
    const rects: Partial<Record<FlowStageId, Rect>> = {};
    for (const stage of knownStages) {
      const id = stage.id as FlowStageId;
      const el = nodeRefs.current[id];
      if (!el) return;
      rects[id] = { x: el.offsetLeft, y: el.offsetTop, w: el.offsetWidth, h: el.offsetHeight };
    }
    const next: Geo = { rects, w: grid.offsetWidth, h: grid.offsetHeight };
    setGeo((prev) => (sameGeo(prev, next) ? prev : next));
  }, [knownStages]);

  useLayoutEffect(() => {
    measure();
  }, [measure]);

  useEffect(() => {
    const grid = gridRef.current;
    if (!grid) return;
    const timer = window.setTimeout(measure, 220);
    const cleanupFns: Array<() => void> = [() => window.clearTimeout(timer)];

    if ("ResizeObserver" in window) {
      const observer = new ResizeObserver(() => measure());
      observer.observe(grid);
      cleanupFns.push(() => observer.disconnect());
    }

    const fonts = document.fonts;
    if (fonts) {
      fonts.ready.then(measure).catch(() => undefined);
    }

    return () => cleanupFns.forEach((cleanup) => cleanup());
  }, [measure]);

  const buildFitView = useCallback((preferCrisp: boolean): View | null => {
    const viewport = viewportRef.current;
    if (!viewport || !geo.w || !geo.h) return null;
    const vw = viewport.clientWidth;
    const vh = viewport.clientHeight;
    let scale = Math.min((vw - 72) / geo.w, (vh - 64) / geo.h, 1);
    if (preferCrisp && scale >= 0.92) scale = 1;
    scale = snapScale(clampScale(scale));
    return {
      s: scale,
      x: snapCoord((vw - geo.w * scale) / 2),
      y: snapCoord(Math.max(24, (vh - geo.h * scale) / 2)),
    };
  }, [geo.h, geo.w]);

  /** 把节点放到视口中央（不小于 minScale）；alignTop 时节点比视口高则改为顶部对齐，保证设置开头可见。 */
  const focusView = useCallback((id: string, minScale: number, alignTop: boolean): View | null => {
    const rect = isFlowStageId(id) ? geo.rects?.[id] : undefined;
    const viewport = viewportRef.current;
    if (!rect || !viewport) return null;
    const s = snapScale(clampScale(Math.max(viewRef.current.s, minScale)));
    const vh = viewport.clientHeight;
    const tall = alignTop && rect.h * s > vh - 2 * JUMP_TOP_GAP;
    return {
      s,
      x: snapCoord(viewport.clientWidth / 2 - (rect.x + rect.w / 2) * s),
      y: snapCoord(tall ? JUMP_TOP_GAP - rect.y * s : vh / 2 - (rect.y + rect.h / 2) * s),
    };
  }, [geo.rects]);

  // 首次使用引导：把指定节点平移到视口中央（遮罩会挡住拖动，用户没法自己把它拖进来）。
  useEffect(() => {
    const onFocus = (event: Event) => {
      const id = (event as CustomEvent<{ id: string }>).detail?.id;
      const next = id ? focusView(id, FOCUS_MIN_SCALE, false) : null;
      if (!next) return;
      stopGlide();
      setView(next);
    };
    window.addEventListener(FLOW_FOCUS_EVENT, onFocus);
    return () => window.removeEventListener(FLOW_FOCUS_EVENT, onFocus);
  }, [focusView, stopGlide]);

  useImperativeHandle(handleRef, () => ({
    focusNode: (id: FlowStageId) => {
      setSelectedId(id);
      const next = focusView(id, JUMP_MIN_SCALE, true);
      if (next) glideTo(next);
    },
  }), [focusView, glideTo]);

  const fit = useCallback(() => {
    const nextView = buildFitView(false);
    if (!nextView) return;
    stopGlide();
    setView(nextView);
    setViewReady(true);
  }, [buildFitView, stopGlide]);

  const applyEntryView = useCallback(() => {
    const nextView = buildFitView(true);
    if (!nextView) return;
    setView(nextView);
    setViewReady(true);
  }, [buildFitView]);

  useLayoutEffect(() => {
    if (geo.w && !fitted.current) {
      fitted.current = true;
      applyEntryView();
    }
  }, [applyEntryView, geo.w]);

  const { conns, handles } = useMemo(() => {
    const nextConns: Connector[] = [];
    const handleMap: Record<string, Handle> = {};
    const rects = geo.rects;
    if (!rects) return { conns: nextConns, handles: [] as Array<[string, Handle]> };

    for (const edge of EDGES) {
      const fromStage = stageById.get(edge.from);
      const toStage = stageById.get(edge.to);
      const fromRect = rects[edge.from];
      const toRect = rects[edge.to];
      if (!fromStage || !toStage || !fromRect || !toRect) continue;

      const status = connectorStatus(fromStage, toStage);
      const optional = Boolean(edge.dashed);
      let d = "";
      let mid = { x: 0, y: 0 };

      if (edge.vertical) {
        const x1 = fromRect.x + fromRect.w / 2;
        const y1 = fromRect.y;
        const x2 = toRect.x + toRect.w / 2;
        const y2 = toRect.y + toRect.h;
        const dy = Math.min(70, Math.max(24, Math.abs(y1 - y2) * 0.5));
        d = `M ${x1} ${y1} C ${x1} ${y1 - dy}, ${x2} ${y2 + dy}, ${x2} ${y2}`;
        mid = { x: (x1 + x2) / 2, y: (y1 + y2) / 2 };
        handleMap[`${edge.from}:t`] = { x: x1, y: y1, status: fromStage.status, optional };
        handleMap[`${edge.to}:b`] = { x: x2, y: y2, status: toStage.status };
      } else {
        const x1 = fromRect.x + fromRect.w;
        const y1 = fromRect.y + fromRect.h / 2;
        const x2 = toRect.x;
        const y2 = toRect.y + toRect.h / 2;
        const dx = Math.min(90, Math.max(30, (x2 - x1) * 0.5));
        d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
        mid = { x: (x1 + x2) / 2, y: (y1 + y2) / 2 };
        handleMap[`${edge.from}:r`] = { x: x1, y: y1, status: fromStage.status, optional };
        handleMap[`${edge.to}:l`] = { x: x2, y: y2, status: toStage.status };
      }

      nextConns.push({
        d,
        status,
        dashed: optional || status === "off",
        optional,
        live: status === "ready" && !edge.dashed,
        // 可选/旁路来源边不再渲染文字气泡，改由 from 端的靛紫菱形端点表达。
        label: edge.labelKey && !optional ? t(edge.labelKey) : undefined,
        mid,
      });
    }

    return { conns: nextConns, handles: Object.entries(handleMap) as Array<[string, Handle]> };
  }, [geo.rects, stageById, t]);

  const zoomFromPoint = useCallback((clientX: number, clientY: number, factor: number) => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const rect = viewport.getBoundingClientRect();
    const px = clientX - rect.left;
    const py = clientY - rect.top;
    stopGlide();
    setView((current) => {
      const nextScale = snapScale(clampScale(current.s * factor));
      const ratio = nextScale / current.s;
      return {
        s: nextScale,
        x: snapCoord(px - (px - current.x) * ratio),
        y: snapCoord(py - (py - current.y) * ratio),
      };
    });
  }, [stopGlide]);

  const handleWheel = useCallback((event: React.WheelEvent<HTMLDivElement>) => {
    event.preventDefault();
    zoomFromPoint(event.clientX, event.clientY, event.deltaY < 0 ? 1.08 : 0.926);
  }, [zoomFromPoint]);

  const handlePointerDown = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    if (event.target instanceof Element && event.target.closest(".flow-node")) return;
    event.preventDefault();
    const base = stopGlide() ?? view;
    pan.current = { sx: event.clientX, sy: event.clientY, ox: base.x, oy: base.y };
    event.currentTarget.setPointerCapture(event.pointerId);
    event.currentTarget.classList.add("is-panning");
    setSelectedId(null);
  }, [stopGlide, view]);

  const handlePointerMove = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    const currentPan = pan.current;
    if (!currentPan) return;
    const x = snapCoord(currentPan.ox + event.clientX - currentPan.sx);
    const y = snapCoord(currentPan.oy + event.clientY - currentPan.sy);
    setView((current) => ({ ...current, x, y }));
  }, []);

  const endPan = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    pan.current = null;
    event.currentTarget.classList.remove("is-panning");
    try {
      event.currentTarget.releasePointerCapture(event.pointerId);
    } catch {
      // Pointer capture may already be released when leaving the viewport.
    }
  }, []);

  const zoomFromCenter = useCallback((factor: number) => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const rect = viewport.getBoundingClientRect();
    zoomFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2, factor);
  }, [zoomFromPoint]);

  return (
    <div
      ref={viewportRef}
      className="flow-viewport"
      onWheel={handleWheel}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={endPan}
      onPointerLeave={endPan}
    >
      <div
        ref={bgRef}
        className="flow-grid-bg"
        style={{
          backgroundSize: `${26 * view.s}px ${26 * view.s}px`,
          backgroundPosition: `${view.x}px ${view.y}px`,
          willChange: "background-size, background-position",
        }}
      />
      <div
        ref={worldRef}
        className={`flow-world ${viewReady ? "is-ready" : ""}`}
        style={{
          transform: `translate3d(${view.x}px, ${view.y}px, 0)`,
          willChange: "transform",
          backfaceVisibility: "hidden",
        }}
      >
        {/* 平移与缩放分两层：Chromium 的 CSS zoom 会连同本元素的 translate 一起缩放（WebKit 不会），
            同一元素上两者并用时平移量随引擎变化；分开后 view.x / view.y 在各引擎都是屏幕像素。 */}
        <div ref={zoomRef} className="flow-world-zoom" style={{ zoom: view.s, willChange: "zoom" }}>
          <div ref={gridRef} className="flow-diagram-grid">
            <Connectors conns={conns} width={geo.w} height={geo.h} />

            {handles.map(([key, handle]) => (
              <span
                key={key}
                className={`flow-handle ${handle.status !== "off" ? "is-active" : ""} ${handle.status} ${handle.optional ? "flow-handle--optional" : ""}`}
                style={{ left: handle.x, top: handle.y }}
              />
            ))}

            {conns.filter((conn) => conn.label).map((conn, index) => (
              <span
                key={`${conn.label}-${index}`}
                className={`flow-edge-label ${conn.dashed ? "flow-edge-label--muted" : ""}`}
                style={{ left: conn.mid.x, top: conn.mid.y }}
              >
                {conn.label}
              </span>
            ))}

            {knownStages.map((stage) => {
              const id = stage.id as FlowStageId;
              const grid = GRID[id];
              const justActivatedValue = justActivatedId?.startsWith(`${stage.id}-`)
                ? justActivatedId.slice(stage.id.length + 1)
                : null;
              return (
                <div
                  key={stage.id}
                  className={`flow-node-cell ${id === "retrieval" || id === "graph" ? "flow-node-cell--branch" : ""}`}
                  ref={(node) => { nodeRefs.current[id] = node; }}
                  style={{ gridColumn: grid.col, gridRow: grid.row }}
                >
                  <FlowNode
                    stage={stage}
                    depMap={depMap}
                    lang={lang}
                    t={t}
                    saving={savingId === stage.id}
                    installing={installingKey}
                    justActivatedValue={justActivatedValue}
                    rebuildingIndex={rebuildingIndex}
                    restartPending={restartPendingIds.has(stage.id)}
                    onEditingChange={onEditingChange}
                    selected={selectedId === stage.id}
                    config={config}
                    settingsItems={settingsItems.filter(
                      (item) => item.home === STAGE_HOME[stage.id as FlowStageId],
                    )}
                    providers={providers}
                    presets={presets}
                    onNotify={onNotify}
                    onSelect={() => setSelectedId(stage.id)}
                    onSwitch={onSwitch}
                    onQuickConfigSave={onQuickConfigSave}
                    onRefresh={onRefresh}
                    onInstall={onInstall}
                    onRebuildIndex={onRebuildIndex}
                    onRestartService={onRestartService}
                    restarting={restarting}
                    onClearMilvusLock={onClearMilvusLock}
                    clearingMilvusLock={clearingMilvusLock}
                    onClose={onClose}
                  />
                </div>
              );
            })}
          </div>
        </div>
      </div>

      <div className="flow-zoom-control" onPointerDown={(event) => event.stopPropagation()}>
        <button type="button" onClick={() => zoomFromCenter(1.12)} aria-label="zoom in"><PlusIcon /></button>
        <span className="flow-zoom-value">{Math.round(view.s * 100)}%</span>
        <button type="button" onClick={() => zoomFromCenter(0.89)} aria-label="zoom out"><MinusIcon /></button>
        <button type="button" onClick={fit} aria-label="fit"><FitIcon /></button>
      </div>
    </div>
  );
}
