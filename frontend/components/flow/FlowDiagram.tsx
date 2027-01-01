"use client";
/**
 * 数据流页的画布容器：平移、缩放，以及点节点后从右侧滑出的详细栏。
 *
 * 视图有两种：自动（随窗口适应，默认）与手动（用户拖过或缩放过，按「适应」还原）。自动时不会把字缩到看不清，
 * 窗口太窄就让图比视口宽，可以拖动。打开详细栏不改缩放，只在选中的节点会被盖住时把图平移开。
 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { PipelineStage } from "@/lib/api";
import { FLOW_FOCUS_EVENT } from "@/lib/tour";
import { useFlowActivity } from "@/lib/useFlowActivity";
import { FlowInspector, type FlowInspectorProps } from "./FlowInspector";
import { NODE_W, POSITION, WORLD } from "./flowLayout";
import { FlowMap } from "./FlowMap";
import { FitIcon, MinusIcon, PlusIcon } from "./Icons";
import { effectiveStages, isFlowStageId, STAGE_HOME, type FlowStageId } from "./model";
import styles from "./FlowMap.module.css";

const INSPECTOR_W = 420;
const MARGIN = 12;
const AUTO_SCALE = { min: 0.92, max: 1.2 };
const MANUAL_SCALE = { min: 0.5, max: 1.6 };
const DRAG_THRESHOLD = 4;

type View = { s: number; x: number; y: number };
type Size = { w: number; h: number };

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

function autoView({ w, h }: Size): View {
  const s = clamp(Math.min((w - 2 * MARGIN) / WORLD.w, (h - 2 * MARGIN) / WORLD.h), AUTO_SCALE.min, AUTO_SCALE.max);
  const spare = w - WORLD.w * s;
  return { s, x: spare > 2 * MARGIN ? spare / 2 : MARGIN, y: Math.max(MARGIN, (h - WORLD.h * s) / 2) };
}

/** 选中的节点要在详细栏左边看得见。 */
function revealed(view: View, size: Size, id: FlowStageId | null): View {
  if (!id) return view;
  const left = view.x + POSITION[id].x * view.s;
  const right = left + NODE_W * view.s;
  const room = size.w - INSPECTOR_W - 2 * MARGIN;
  if (right > room) return { ...view, x: view.x - (right - room) };
  return left < MARGIN ? { ...view, x: view.x + MARGIN - left } : view;
}

type Shared = Omit<FlowInspectorProps,
  "stage" | "active" | "saving" | "installing" | "justActivatedValue" | "restartPending" | "onSelect" | "onDismiss">;

export function FlowDiagram({
  stages, savingId, installingKey, justActivatedId, restartPendingIds, settingsItems, onEditingChange, ...shared
}: Shared & {
  stages: PipelineStage[];
  savingId: string | null;
  installingKey: string | null;
  justActivatedId: string | null;
  restartPendingIds: Set<string>;
}) {
  const { lang, t } = shared;
  const known = useMemo(() => effectiveStages(stages), [stages]);
  const activity = useFlowActivity();
  const [selected, setSelected] = useState<FlowStageId | null>(null);
  // 打开过的详细栏保持挂载：切到别的节点时，没保存的改动还在。
  const [opened, setOpened] = useState<FlowStageId[]>([]);
  const [editing, setEditing] = useState<ReadonlySet<string>>(new Set());

  // ── 视图 ──
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState<Size | null>(null);
  const [manual, setManual] = useState<View | null>(null);
  const [dragging, setDragging] = useState(false);
  // 开合详细栏、点「适应」时滑过去；拖动与滚轮要跟手，不加过渡。
  const [glide, setGlide] = useState(true);

  const select = useCallback((id: FlowStageId) => {
    setSelected(id);
    setOpened((prev) => (prev.includes(id) ? prev : [...prev, id]));
    setGlide(true);
    // 手动视图只在选中的那一刻让开一次，之后随便拖。
    setManual((prev) => (prev && size ? revealed(prev, size, id) : prev));
  }, [size]);
  const dismiss = useCallback(() => { setSelected(null); setGlide(true); }, []);

  const handleEditing = useCallback((id: string, on: boolean) => {
    setEditing((prev) => {
      if (prev.has(id) === on) return prev;
      const next = new Set(prev);
      if (on) next.add(id); else next.delete(id);
      return next;
    });
    onEditingChange?.(id, on);
  }, [onEditingChange]);

  useEffect(() => {
    const onFocus = (e: Event) => {
      const id = (e as CustomEvent<{ id: string }>).detail?.id;
      if (id && isFlowStageId(id)) select(id);
    };
    const onKey = (e: KeyboardEvent) => {
      // 详细栏里的下拉、弹窗自己也用 Esc 关闭：焦点在输入控件里时不抢。
      if (e.key === "Escape" && !(e.target as HTMLElement | null)?.closest?.("input, textarea, select, [role=dialog]")) dismiss();
    };
    window.addEventListener(FLOW_FOCUS_EVENT, onFocus);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener(FLOW_FOCUS_EVENT, onFocus);
      window.removeEventListener("keydown", onKey);
    };
  }, [select, dismiss]);

  useLayoutEffect(() => {
    const el = viewportRef.current;
    if (!el) return undefined;
    const measure = () => setSize({ w: el.clientWidth, h: el.clientHeight });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const view = useMemo(
    () => (size ? manual ?? revealed(autoView(size), size, selected) : null),
    [size, manual, selected],
  );
  const viewRef = useRef(view);
  useEffect(() => { viewRef.current = view; }, [view]);

  const zoomAt = useCallback((factor: number, px: number, py: number) => {
    const v = viewRef.current;
    if (!v) return;
    const s = clamp(v.s * factor, MANUAL_SCALE.min, MANUAL_SCALE.max);
    const ratio = s / v.s;
    setGlide(false);
    setManual({ s, x: px - (px - v.x) * ratio, y: py - (py - v.y) * ratio });
  }, []);
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return undefined;
    // 要拦下页面滚动，不能用 React 的 onWheel（被动监听）。详细栏里的滚轮照常滚动内容。
    const onWheel = (e: WheelEvent) => {
      if ((e.target as HTMLElement).closest(`.${styles.inspector}`)) return;
      e.preventDefault();
      const box = el.getBoundingClientRect();
      zoomAt(e.deltaY < 0 ? 1.08 : 0.926, e.clientX - box.left, e.clientY - box.top);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt]);

  const drag = useRef<{ x: number; y: number; from: View; moved: boolean } | null>(null);
  const onPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement;
    // 详细栏打开的弹窗挂在页面别处，但 React 事件会冒泡到这里：不在画布里的一律不管。
    if (e.button !== 0 || !view || !e.currentTarget.contains(target)) return;
    if (target.closest("button, [data-flow-overlay]")) return;
    drag.current = { x: e.clientX, y: e.clientY, from: view, moved: false };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    if (!d.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
    d.moved = true;
    setDragging(true);
    setGlide(false);
    setManual({ ...d.from, x: d.from.x + dx, y: d.from.y + dy });
  };
  const onPointerUp = () => {
    // 没拖动 = 点了空白处：收起详细栏。
    if (drag.current && !drag.current.moved) dismiss();
    drag.current = null;
    setDragging(false);
  };

  const zoomCentre = (factor: number) => size && zoomAt(factor, size.w / 2, size.h / 2);

  return (
    <div
      ref={viewportRef}
      className={`flow-viewport ${dragging ? "is-panning" : ""}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
    >
      {view && (
        <>
          <div
            className="flow-grid-bg"
            style={{ backgroundSize: `${26 * view.s}px ${26 * view.s}px`, backgroundPosition: `${view.x}px ${view.y}px` }}
          />
          <div
            className={`${styles.world} ${glide ? styles.glide : ""}`}
            style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})` }}
          >
            <FlowMap
              stages={known}
              rawStages={stages}
              selectedId={selected}
              editing={editing}
              restartPending={restartPendingIds}
              activity={activity}
              lang={lang}
              t={t}
              onSelect={select}
            />
          </div>
        </>
      )}

      <div data-flow-overlay className="flow-zoom-control" style={selected ? { right: INSPECTOR_W + 16 } : undefined}>
        <button type="button" onClick={() => zoomCentre(1.12)} aria-label={t("flow_zoom_in")}><PlusIcon /></button>
        <span className="flow-zoom-value">{Math.round((view?.s ?? 1) * 100)}%</span>
        <button type="button" onClick={() => zoomCentre(0.89)} aria-label={t("flow_zoom_out")}><MinusIcon /></button>
        <button type="button" onClick={() => { setGlide(true); setManual(null); }} aria-label={t("flow_zoom_fit")}><FitIcon /></button>
      </div>

      <div data-flow-overlay className={`${styles.inspector} ${selected ? styles.open : ""}`} style={{ width: INSPECTOR_W }}>
        {known.filter((stage) => opened.includes(stage.id as FlowStageId)).map((stage) => (
          <FlowInspector
            key={stage.id}
            {...shared}
            stage={stage}
            active={selected === stage.id}
            saving={savingId === stage.id}
            installing={installingKey}
            justActivatedValue={justActivatedId?.startsWith(`${stage.id}-`) ? justActivatedId.slice(stage.id.length + 1) : null}
            restartPending={restartPendingIds.has(stage.id)}
            settingsItems={settingsItems.filter((item) => item.home === STAGE_HOME[stage.id as FlowStageId])}
            onEditingChange={handleEditing}
            onSelect={select}
            onDismiss={dismiss}
          />
        ))}
      </div>
    </div>
  );
}
