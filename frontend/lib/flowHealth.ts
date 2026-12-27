import type { CapabilitiesData, PipelineStage } from "@/lib/api";

export type WorkflowStatus = "red" | "green" | "purple";

const CORE_STAGE_IDS = new Set(["ingest", "embedding", "vector_store", "retrieval", "ask", "models"]);
const OPTIONAL_STAGE_IDS = new Set(["zotero", "graph", "notion", "r2"]);

export function deriveWorkflowStatus(caps: CapabilitiesData | null | undefined): WorkflowStatus {
  if (!caps) return "red";
  const stages = new Map(caps.pipeline.map((stage) => [stage.id, stage]));
  const coreReady = [...CORE_STAGE_IDS].every((id) => {
    const stage = stages.get(id);
    return Boolean(stage && stage.status === "ready" && stage.configured !== false);
  });
  const optionalBroken = caps.pipeline.some((stage) => (
    OPTIONAL_STAGE_IDS.has(stage.id) &&
    stage.configured === true &&
    stage.status === "degraded"
  ));
  if (!coreReady || optionalBroken) return "red";

  const zotero = stages.get("zotero");
  if (isReadyEnabled(zotero) || isReadyEnabled(stages.get("r2"))) return "purple";
  return "green";
}

function isReadyEnabled(stage: PipelineStage | undefined): boolean {
  return Boolean(stage && stage.configured === true && stage.status === "ready");
}

export type EmbeddingIssue = {
  probeStatus: "timeout" | "failed" | "background_ready";
  reason: string;
};

/** 已配置 Embedding 但启动探针超时/失败/后台就绪时返回摘要；未配置或就绪返回 null。 */
export function extractEmbeddingIssue(caps: CapabilitiesData | null | undefined): EmbeddingIssue | null {
  if (!caps) return null;
  const stage = caps.pipeline.find((item) => item.id === "embedding");
  if (!stage || stage.configured !== true || stage.status === "ready") return null;
  const rawStatus = String(stage.detail?.probe_status ?? "");
  if (rawStatus !== "timeout" && rawStatus !== "failed" && rawStatus !== "background_ready") {
    return null;
  }
  const reason = typeof stage.detail?.reason === "string" ? stage.detail.reason.trim() : "";
  return { probeStatus: rawStatus, reason };
}
