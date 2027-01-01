"use client";
/** 数据流画布的内容：节点 + 河道。只管画；平移、缩放、详细栏在 FlowDiagram。 */
import React, { useMemo } from "react";
import type { PipelineStage } from "@/lib/api";
import type { Lang, TFunc } from "@/lib/i18n";
import {
  layoutRivers, NODE_H, NODE_W, pathOf, pointOn, POSITION, related, type River, WORLD,
} from "./flowLayout";
import { firstToFix, isBusy, stageLine, waterOf, type FlowActivity } from "./flowStatus";
import { StageIcon } from "./Icons";
import { isFlowStageId, NODE_LABEL_KEYS, STAGE_META, type FlowStageId } from "./model";
import styles from "./FlowMap.module.css";

const cx = (...names: Array<string | false | undefined>) => names.filter(Boolean).join(" ");

const STATUS_COLOR: Record<PipelineStage["status"], string> = {
  ready: "var(--ok)", degraded: "var(--warn)", off: "var(--fg-subtle)", info: "var(--info)",
};

/** 每秒流过的像素、水珠间隔与拖尾长度。 */
const MAIN = { speed: 66, gap: 78, tail: 24 };
const SIDE = { speed: 46, gap: 104, tail: 16 };
const BUSY_FACTOR = 2.4;
const QUEUE_DOTS = 8;

function toMap(stages: PipelineStage[]): Map<FlowStageId, PipelineStage> {
  const out = new Map<FlowStageId, PipelineStage>();
  for (const s of stages) if (isFlowStageId(s.id)) out.set(s.id, s);
  return out;
}

function Stream({ river, index, busy }: { river: River; index: number; busy: boolean }) {
  const { speed, gap, tail } = river.main ? MAIN : SIDE;
  const d = pathOf(river.curve);
  const vars = (shift: number) => ({
    ["--from" as string]: `${gap - shift}px`,
    ["--to" as string]: `${-shift}px`,
    ["--t" as string]: `${gap / (speed * (busy ? BUSY_FACTOR : 1))}s`,
    // 各条线错开起步，整张图不会同一拍闪动。
    ["--delay" as string]: `${-((index * 0.37) % 2)}s`,
  });
  return (
    <>
      <path d={d} className={styles.tail} strokeDasharray={`${tail} ${gap - tail}`} style={vars(0)} />
      <path d={d} className={styles.head} strokeDasharray={`0.1 ${gap - 0.1}`} style={vars(tail)} />
    </>
  );
}

/** 停在门口排队的水珠。 */
function Queue({ river }: { river: River }) {
  const count = Math.min(QUEUE_DOTS, Math.floor(river.length / 10));
  return Array.from({ length: count }, (_, i) => {
    const p = pointOn(river.curve, 1 - (8 + i * 9.5) / river.length);
    return <circle key={i} cx={p.x} cy={p.y} r={2.8} className={styles.queue} style={{ animationDelay: `${i * 0.14}s` }} />;
  });
}

export const FlowMap = React.memo(function FlowMap({
  stages, rawStages, selectedId, editing, restartPending, activity, lang, t, onSelect,
}: {
  /** 状态已沿上游级联。 */
  stages: PipelineStage[];
  /** 后端原样给的状态，用来找出最先该处理的那个。 */
  rawStages: PipelineStage[];
  selectedId: FlowStageId | null;
  editing: ReadonlySet<string>;
  restartPending: ReadonlySet<string>;
  activity: ReadonlySet<FlowActivity>;
  lang: Lang;
  t: TFunc;
  onSelect: (id: FlowStageId) => void;
}) {
  const byId = useMemo(() => toMap(stages), [stages]);
  const raw = useMemo(() => toMap(rawStages), [rawStages]);
  const offKey = stages.filter((s) => s.status === "off").map((s) => s.id).join(",");
  const rivers = useMemo(
    () => layoutRivers(new Set(offKey.split(",").filter(isFlowStageId))).filter((r) => byId.has(r.from) && byId.has(r.to)),
    [offKey, byId],
  );
  const near = useMemo(() => (selectedId ? related(selectedId) : null), [selectedId]);
  const start = firstToFix(raw);
  const color = (id: FlowStageId) => STATUS_COLOR[byId.get(id)?.status ?? "off"];

  return (
    <div className={near ? styles.dim : undefined} style={{ width: WORLD.w, height: WORLD.h, position: "relative" }}>
      <svg className={styles.layer} aria-hidden="true">
        <defs>
          {rivers.filter((r) => !r.idle).map((r) => (
            <linearGradient key={r.key} id={`river-${r.key}`} gradientUnits="userSpaceOnUse"
              x1={r.ends[0].x} x2={r.ends[1].x} y1={r.ends[0].y} y2={r.ends[1].y}>
              <stop offset="0" style={{ stopColor: color(r.from) }} />
              <stop offset="1" style={{ stopColor: color(r.to) }} />
            </linearGradient>
          ))}
        </defs>
        {rivers.map((r, i) => {
          const water = waterOf(r, byId);
          const busy = isBusy(r, activity);
          return (
            <g key={r.key} style={{ ["--st" as string]: color(r.from) }}
              className={cx(styles.river, !r.main && styles.side, water === "dry" && styles.dry, busy && styles.busy,
                near?.has(r.from) && near.has(r.to) && styles.near)}>
              {r.idle
                ? <path d={pathOf(r.curve)} className={styles.hair} />
                : <path d={r.bed} className={styles.bed} fill={`url(#river-${r.key})`} />}
              {water === "flow" && <Stream river={r} index={i} busy={busy} />}
              {water === "pool" && <Queue river={r} />}
            </g>
          );
        })}
      </svg>

      {[...byId.entries()].map(([id, stage]) => {
        const label = t(NODE_LABEL_KEYS[id]);
        const unsaved = editing.has(id);
        const line = unsaved ? t("flow_line_unsaved")
          : restartPending.has(id) ? t("flow_status_pending_restart")
          : stageLine(id, byId, raw, lang, t);
        return (
          <button
            key={id}
            type="button"
            // 详细栏打开时引导要高亮的是详细栏，见 FlowDiagram。
            data-tour={selectedId === id ? undefined : `node-${id}`}
            aria-pressed={selectedId === id}
            title={`${t(STAGE_META[id].titleKey)}\n${line}`}
            className={cx(styles.node, styles[stage.status], selectedId === id && styles.selected, near?.has(id) && styles.near)}
            style={{ left: POSITION[id].x, top: POSITION[id].y, width: NODE_W, height: NODE_H }}
            onClick={() => onSelect(id)}
          >
            <span className={styles.icon}><StageIcon name={STAGE_META[id].icon} /></span>
            <span className={styles.name}>{label}</span>
            <span className={cx(styles.line, unsaved && styles.unsaved)}>{line}</span>
          </button>
        );
      })}

      {/* 接口画在节点之上，压住边框，像插进去的一截。 */}
      <svg className={cx(styles.layer, styles.ports)} aria-hidden="true">
        {rivers.filter((r) => !r.idle).flatMap((r) => r.ends.map((p, i) => {
          const vertical = r.to === "notion";
          const long = r.width + 2;
          return (
            <rect key={`${r.key}-${i}`} rx={2.5} width={vertical ? long : 5} height={vertical ? 5 : long}
              x={p.x - (vertical ? long : 5) / 2} y={p.y - (vertical ? 5 : long) / 2}
              className={cx(styles.port, near?.has(r.from) && near.has(r.to) && styles.near)}
              style={{ ["--st" as string]: color(i === 0 ? r.from : r.to) }} />
          );
        }))}
      </svg>

      {start && (
        <div className={styles.start} style={{ left: POSITION[start].x + 12, top: POSITION[start].y + NODE_H + 8 }}>
          ↑ {t("flow_start_here")}
        </div>
      )}
    </div>
  );
});
