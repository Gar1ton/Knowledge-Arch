/** 数据流画布上每个节点的一行状态、堵在哪里、先处理哪个（纯函数）。 */
import type { PipelineStage } from "@/lib/api";
import type { I18nKey, Lang, TFunc } from "@/lib/i18n";
import type { RiverSpec } from "./flowLayout";
import { backendLabel, EDGES, NODE_LABEL_KEYS, type FlowStageId } from "./model";

/** 正在跑的后台任务，按它推动的那段河道命名。 */
export type FlowActivity = "zotero" | "ingest" | "index" | "graph" | "notion";

/** 出问题时先处理哪个：排在前面的没好，后面的多半只是在等它。 */
const FIX_ORDER: FlowStageId[] = ["providers", "models", "embedding", "vector_store", "ingest", "retrieval", "graph",
  "ask", "external", "zotero", "notion", "r2"];

export type StageMap = ReadonlyMap<FlowStageId, PipelineStage>;

/**
 * flow = 在流；pool = 流到门口停下排队（上一环好了、这一环没好）；dry = 上一环没好，没有东西流过来；idle = 没启用。
 * 只有主干会排队：支流送来的是模型、设置之类，不会积压。
 */
export type Water = "flow" | "pool" | "dry" | "idle";

export function waterOf(river: RiverSpec, stages: StageMap): Water {
  const from = stages.get(river.from)?.status;
  const to = stages.get(river.to)?.status;
  if (!from || !to || from === "off" || to === "off") return "idle";
  if (from === "degraded") return "dry";
  return to === "degraded" && river.main ? "pool" : "flow";
}

/** 后台任务正在推动这条线。 */
export function isBusy(river: RiverSpec, active: ReadonlySet<FlowActivity>): boolean {
  const key = `${river.from}-${river.to}`;
  return (active.has("zotero") && key === "zotero-ingest")
    || (active.has("ingest") && (key === "ingest-embedding" || key === "embedding-vector_store"))
    || (active.has("index") && key === "embedding-vector_store")
    || (active.has("graph") && key === "vector_store-graph")
    || (active.has("notion") && key === "ask-notion");
}

/** 该先设置的节点；都正常时为 null。`raw` 是后端给的状态（未经上游级联）。 */
export function firstToFix(raw: StageMap): FlowStageId | null {
  return FIX_ORDER.find((id) => raw.get(id)?.status === "degraded") ?? null;
}

function upstreamAtFault(id: FlowStageId, stages: StageMap): FlowStageId | undefined {
  return EDGES.find((e) => e.to === id && !e.dashed && stages.get(e.from)?.status === "degraded")?.from;
}

/** 节点上的一行字：正常时写最有用的事实，不正常时写在等什么。 */
export function stageLine(id: FlowStageId, stages: StageMap, raw: StageMap, lang: Lang, t: TFunc): string {
  const stage = stages.get(id);
  if (!stage) return "";
  const d = stage.detail;
  const count = (key: string) => (typeof d[key] === "number" ? d[key] as number : 0);
  const waiting = (other: FlowStageId) => t("flow_line_waiting", { name: t(NODE_LABEL_KEYS[other]) });
  if (stage.status === "off") return t("flow_line_off");

  if (stage.status === "degraded") {
    if (id === "providers") return t("flow_line_no_connection");
    if (id === "models" || id === "embedding") {
      if (raw.get("providers")?.status === "degraded") return waiting("providers");
      const probe = String(d.probe_status ?? "");
      return t(probe === "timeout" || probe === "failed" ? "flow_line_unreachable" : "flow_line_no_model");
    }
    if (id === "vector_store" && d.waiting_for_embedding !== true && count("pending_reindex_count") > 0) {
      return t("flow_line_pending", { n: count("pending_reindex_count") });
    }
    const up = upstreamAtFault(id, stages);
    return up ? waiting(up) : t("flow_status_degraded" as I18nKey);
  }

  const library = stages.get("vector_store")?.detail;
  switch (id) {
    case "providers": return t("flow_line_connections", { n: count("count") });
    case "ingest":
      return typeof library?.document_count === "number"
        ? t("flow_line_papers", { n: library.document_count.toLocaleString() }) : t("flow_status_ready");
    case "vector_store": return t("flow_line_chunks", { n: count("chunk_count").toLocaleString() });
    case "external": return t("flow_line_tools", { n: count("tools_enabled") });
    case "retrieval": {
      const engines = Array.isArray(d.engines) ? d.engines.length : 0;
      return t(engines > 1 ? "flow_line_hybrid" : "flow_line_lexical");
    }
    case "embedding": return String(d.model || "") || backendLabel(stage.current, lang);
    case "models": return String(d.chat || "") || t("flow_status_ready");
    default: return t("flow_status_ready");
  }
}
