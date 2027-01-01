/**
 * 数据流画布的版面：节点位置、连线走向与汇流（纯函数，测试见 tests/frontend/test_flow_layout.py）。
 *
 * 连线只有一种形状：水平出、水平进的曲线，主干粗、支流细。多条线接在节点同一侧时并排排开，不挤在一个点上；
 * 两端同高的主干固定在正中，保证笔直。没启用的线只画细虚线，不占位置。唯一的例外是 Notion：它在问答正上方，走竖线。
 */
import type { FlowStageId } from "./model";

export const NODE_W = 158;
export const NODE_H = 66;
export const WORLD = { w: 1428, h: 462 };

const COL = 250;
const at = (col: number, y: number) => ({ x: 10 + col * COL, y });

export const POSITION: Record<FlowStageId, { x: number; y: number }> = {
  zotero: at(0, 184),
  ingest: at(1, 184),
  providers: at(1, 332),
  r2: at(2, 58),
  embedding: at(2, 184),
  vector_store: at(3, 184),
  retrieval: at(4, 88),
  graph: at(4, 184),
  models: at(4, 280),
  external: at(4, 376),
  notion: at(5, 58),
  ask: at(5, 232),
};

export type RiverSpec = { from: FlowStageId; to: FlowStageId; main?: boolean };

/** 画出来的连线。比状态级联用的 EDGES 多一条：模型供应商也供给向量化。 */
export const RIVERS: readonly RiverSpec[] = [
  { from: "zotero", to: "ingest" },
  { from: "ingest", to: "r2" },
  { from: "ingest", to: "embedding", main: true },
  { from: "embedding", to: "vector_store", main: true },
  { from: "vector_store", to: "retrieval", main: true },
  { from: "vector_store", to: "graph" },
  { from: "retrieval", to: "ask", main: true },
  { from: "graph", to: "ask" },
  { from: "providers", to: "embedding" },
  { from: "providers", to: "models" },
  { from: "models", to: "ask" },
  { from: "external", to: "ask" },
  { from: "ask", to: "notion" },
];

/** 三次贝塞尔：起点、两个控制点、终点。 */
export type Curve = [number, number, number, number, number, number, number, number];

export type River = RiverSpec & {
  key: string;
  width: number;
  idle: boolean;
  curve: Curve;
  /** 河道的外形；没启用的线为空。 */
  bed: string;
  length: number;
  /** 两端接口的中心。 */
  ends: Array<{ x: number; y: number }>;
};

const MAIN_WIDTH = 14;
const SIDE_WIDTH = 7;
const PORT_GAP = 4;
const isVertical = (r: RiverSpec) => r.to === "notion";

function curveOf(r: RiverSpec, y1: number, y2: number, offset = 0): Curve {
  const a = POSITION[r.from];
  const b = POSITION[r.to];
  if (isVertical(r)) {
    const x = a.x + NODE_W / 2 + offset;
    const bottom = b.y + NODE_H;
    return [x, a.y, x, a.y - 30, x, bottom + 30, x, bottom];
  }
  const x1 = a.x + NODE_W;
  const x2 = b.x;
  const d = x2 - x1;
  // 跨好几列的长线：先平着走远，快到时再抬起来。
  const long = d > COL;
  const k1 = long ? d * 0.62 : d * 0.5;
  const k2 = long ? Math.min(d * 0.38, 110) : d * 0.5;
  return [x1, y1 + offset, x1 + k1, y1 + offset, x2 - k2, y2 + offset, x2, y2 + offset];
}

export function pointOn(c: Curve, t: number): { x: number; y: number } {
  const u = 1 - t;
  const mix = (i: 0 | 1) =>
    u ** 3 * c[i] + 3 * u * u * t * c[i + 2] + 3 * u * t * t * c[i + 4] + t ** 3 * c[i + 6];
  return { x: mix(0), y: mix(1) };
}

export function pathOf(c: Curve): string {
  const n = c.map((v) => Math.round(v * 10) / 10);
  return `M${n[0]} ${n[1]}C${n[2]} ${n[3]},${n[4]} ${n[5]},${n[6]} ${n[7]}`;
}

function lengthOf(c: Curve): number {
  let total = 0;
  let last = pointOn(c, 0);
  for (let i = 1; i <= 40; i++) {
    const p = pointOn(c, i / 40);
    total += Math.hypot(p.x - last.x, p.y - last.y);
    last = p;
  }
  return total;
}

/** 算出全部连线。`off` 是没启用的节点。 */
export function layoutRivers(off: ReadonlySet<FlowStageId>): River[] {
  const idle = (r: RiverSpec) => off.has(r.from) || off.has(r.to);
  const width = (r: RiverSpec) => (r.main ? MAIN_WIDTH : SIDE_WIDTH);
  const mid = (id: FlowStageId) => POSITION[id].y + NODE_H / 2;
  const port = { from: new Map<RiverSpec, number>(), to: new Map<RiverSpec, number>() };

  for (const end of ["from", "to"] as const) {
    const other = end === "from" ? "to" : "from";
    for (const id of Object.keys(POSITION) as FlowStageId[]) {
      const here = RIVERS.filter((r) => r[end] === id);
      for (const r of here) port[end].set(r, mid(id));
      const live = here
        .filter((r) => !idle(r) && !isVertical(r))
        .sort((a, b) => POSITION[a[other]].y - POSITION[b[other]].y);
      const straight = live.findIndex((r) => r.main && POSITION[r.from].y === POSITION[r.to].y);
      const total = live.reduce((sum, r) => sum + width(r) + PORT_GAP, -PORT_GAP);
      // 有笔直的主干时以它为中心往上下排，否则整组居中。
      const above = live.slice(0, Math.max(0, straight)).reduce((sum, r) => sum + width(r) + PORT_GAP, 0);
      let y = straight >= 0 ? mid(id) - MAIN_WIDTH / 2 - above : mid(id) - total / 2;
      for (const r of live) {
        port[end].set(r, y + width(r) / 2);
        y += width(r) + PORT_GAP;
      }
    }
  }

  return RIVERS.map((r) => {
    const y1 = port.from.get(r) ?? 0;
    const y2 = port.to.get(r) ?? 0;
    const w = width(r);
    const curve = curveOf(r, y1, y2);
    let bed = "";
    if (!idle(r)) {
      const top = curveOf(r, y1, y2, -w / 2);
      const low = curveOf(r, y1, y2, w / 2);
      const back: Curve = [low[6], low[7], low[4], low[5], low[2], low[3], low[0], low[1]];
      bed = `${pathOf(top)}${pathOf(back).replace("M", "L")}Z`;
    }
    return {
      ...r,
      key: `${r.from}-${r.to}`,
      width: w,
      idle: idle(r),
      curve,
      bed,
      length: lengthOf(curve),
      ends: [{ x: curve[0], y: curve[1] }, { x: curve[6], y: curve[7] }],
    };
  });
}

/** 与某个节点有上下游关系的节点（含自己）：选中它时其余的淡下去。 */
export function related(id: FlowStageId): Set<FlowStageId> {
  const out = new Set<FlowStageId>([id]);
  for (const [near, far] of [["to", "from"], ["from", "to"]] as const) {
    const queue: FlowStageId[] = [id];
    while (queue.length) {
      const current = queue.pop();
      for (const r of RIVERS) {
        if (r[near] === current && !out.has(r[far])) {
          out.add(r[far]);
          queue.push(r[far]);
        }
      }
    }
  }
  return out;
}
