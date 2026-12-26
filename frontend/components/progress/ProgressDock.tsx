"use client";

// 统一进度面板（左下角浮动停靠）。识图（2.1.0）也在这里显示，可取消。
//
// 为什么存在：Milvus 构建、LightRAG 图谱、Zotero 同步、文档摄入原本各自散落（FilePanel 内卡片、
// 未挂载的 BuildWidget、纯 spinner）。本组件聚合各类后台任务的 `/active` 轮询，统一成一个可收起/展开、
// 空闲时完全隐藏、优先于 Modal（低于 Toast）的浮动停靠面板。泛化自 `components/build/BuildWidget.tsx`。

import React, { useCallback, useContext, useEffect, useRef, useState } from "react";
import {
  cancelBuildJob,
  getActiveBuildJob,
  getActiveIngestJob,
  getActiveMilvusBuildJob,
  getActiveNotionSyncJob,
  getActiveZoteroSyncJob,
  pauseBuildJob,
  resumeBuildJob,
  type IngestJob,
  type MilvusBuildJob,
} from "@/lib/api";
import { I18nContext, type TFunc } from "@/lib/i18n";
import { getUploadBatch } from "@/lib/uploadBatch";
import { cancelVisionBuild, getActiveVisionJob } from "@/lib/visionApi";
import { getActiveOcrJob, publishOcrJob, type OcrJob } from "@/lib/ocrApi";
import { notifyDocumentsChanged } from "@/lib/documentEvents";
import { useConsole } from "@/lib/ConsoleContext";
import { Z } from "@/lib/zLayers";
import { useToast } from "@/components/ui/Toast";
import { notifyDesktop } from "@/lib/backend";
import { RowButton } from "@/components/progress/RowButton";

// ─── 归一化模型 ───────────────────────────────────────────────

type DockKind =
  | "zotero_sync"
  | "notion_sync"
  | "milvus_build"
  | "graph_build"
  | "ingest"
  | "vision_build"
  | "ocr";

interface DockJob {
  key: string;
  kind: DockKind;
  jobId: string;
  label: string;
  sub: string; // stage_label / collection / title
  pct: number | null;
  detail: string; // 计数明细行
  status: string;
  active: boolean;
  paused: boolean;
  recentError: string;
  collection: string; // graph 行的暂停/跳转需要
}

const POLL_ACTIVE_MS = 1200;
const POLL_IDLE_MS = 3000;

function pctOf(percent: number | null | undefined): number | null {
  return typeof percent === "number" && percent >= 0 ? Math.min(100, Math.round(percent)) : null;
}

/** 向量重建的计数按当前阶段显示（百分比是清洗 + 索引两段合并的，单看索引篇数会对不上）。 */
function milvusDetail(job: MilvusBuildJob, t: TFunc): string {
  const cleaning = job.stage === "data_cleaning" && (job.total_clean_docs ?? 0) > 0;
  const counts = cleaning
    ? t("progress_dock_milvus_cleaning", { done: job.processed_clean_docs ?? 0, total: job.total_clean_docs ?? 0 })
    : t("progress_dock_milvus_indexing", {
        done: job.processed_index_docs ?? job.processed_docs ?? 0,
        total: job.total_index_docs || job.total_docs || 0,
      });
  return job.failed_docs ? `${counts} · ${t("progress_dock_failed", { n: job.failed_docs })}` : counts;
}

/** 摄入行：文件 X/Y（文件面板一批上传时）· 第 X/Y 步 · 标题。 */
function ingestDetail(job: IngestJob, t: TFunc): string {
  const parts: string[] = [];
  const batch = getUploadBatch();
  if (job.status === "running" && batch && batch.total > 1) {
    parts.push(t("progress_dock_ingest_file", { done: batch.current, total: batch.total }));
  }
  if (job.status === "running" && job.step && job.step_total) {
    parts.push(t("progress_dock_ingest_step", { step: job.step, total: job.step_total }));
  }
  if (job.title) parts.push(job.title);
  return parts.join(" · ");
}

/** OCR 行：第 X/Y 页 · 后面还有几篇；结束后改报总数。 */
function ocrDetail(job: OcrJob, t: TFunc): string {
  if (job.status !== "running") {
    return t("progress_dock_ocr_total", { docs: job.finished_docs, pages: job.recognized_pages });
  }
  const pages = t("progress_dock_ocr_pages", { done: job.done_pages, total: job.total_pages });
  return job.waiting_docs ? `${pages} · ${t("progress_dock_ocr_waiting", { n: job.waiting_docs })}` : pages;
}

// ─── 轮询 hook：各源并行拉取并归一化 ──────────────────────────

function useProgressJobs(): DockJob[] {
  const { t } = useContext(I18nContext);
  const { toast } = useToast();
  // 后台任务的完成 / 失败提示：窗口内用 toast；窗口不在前台时另发系统通知（桌面壳）。
  const announce = useCallback((message: string, kind: "ok" | "error" | "info") => {
    toast(message, kind);
    if (typeof document !== "undefined" && (document.hidden || !document.hasFocus())) {
      void notifyDesktop("Knowledge Arch", message);
    }
  }, [toast]);
  const [jobs, setJobs] = useState<DockJob[]>([]);
  const anyActiveRef = useRef(false);
  const notifiedZoteroRef = useRef<Set<string>>(new Set());
  const notifiedNotionRef = useRef<Set<string>>(new Set());
  const notifiedVisionRef = useRef<Set<string>>(new Set());
  const notifiedOcrRef = useRef<Set<string>>(new Set());
  // 上次看到的「任务 + 正在识别的文档 + 状态」：变了就说明有一篇做完或换了一篇，列表要重新加载。
  const ocrMarkRef = useRef("");
  // 单次轮询请求超时/网络抖动不代表任务已结束：失败的那一路沿用上次成功值，
  // 避免后端短暂阻塞（如同步期间的 PDF 解析）把整个面板闪没。
  const lastRef = useRef<{
    zotero: Awaited<ReturnType<typeof getActiveZoteroSyncJob>>;
    notion: Awaited<ReturnType<typeof getActiveNotionSyncJob>>;
    milvus: Awaited<ReturnType<typeof getActiveMilvusBuildJob>>;
    graph: Awaited<ReturnType<typeof getActiveBuildJob>>;
    ingest: Awaited<ReturnType<typeof getActiveIngestJob>>;
    vision: Awaited<ReturnType<typeof getActiveVisionJob>>;
    ocr: Awaited<ReturnType<typeof getActiveOcrJob>>;
  }>({ zotero: null, notion: null, milvus: null, graph: null, ingest: null, vision: null, ocr: null });

  const poll = useCallback(async () => {
    const [zoteroResult, notionResult, milvusResult, graphResult, ingestResult, visionResult, ocrResult] =
      await Promise.allSettled([
        getActiveZoteroSyncJob(),
        getActiveNotionSyncJob(),
        getActiveMilvusBuildJob(),
        getActiveBuildJob(),
        getActiveIngestJob(),
        getActiveVisionJob(),
        getActiveOcrJob(),
      ]);
    const last = lastRef.current;
    const zotero = zoteroResult.status === "fulfilled" ? zoteroResult.value : last.zotero;
    const notion = notionResult.status === "fulfilled" ? notionResult.value : last.notion;
    const milvus = milvusResult.status === "fulfilled" ? milvusResult.value : last.milvus;
    const graph = graphResult.status === "fulfilled" ? graphResult.value : last.graph;
    const ingest = ingestResult.status === "fulfilled" ? ingestResult.value : last.ingest;
    const vision = visionResult.status === "fulfilled" ? visionResult.value : last.vision;
    const ocr = ocrResult.status === "fulfilled" ? ocrResult.value : last.ocr;
    lastRef.current = { zotero, notion, milvus, graph, ingest, vision, ocr };
    const next: DockJob[] = [];

    if (zotero) {
      if (zotero.status !== "running") {
        const notifyKey = `${zotero.job_id}:${zotero.status}`;
        if (!notifiedZoteroRef.current.has(notifyKey)) {
          notifiedZoteroRef.current.add(notifyKey);
          if (zotero.status === "success") announce(t("zotero_sync_done"), "ok");
          else if (zotero.status === "partial_failure") {
            announce(zotero.recent_error || t("zotero_sync_partial"), "error");
          } else if (zotero.status === "error") {
            announce(zotero.recent_error || t("zotero_sync_failed"), "error");
          }
        }
      }
      // 增量同步里，未变化文档会被跳过（skipped_unchanged），后端 progress_percent() 已把它计入完成度；
      // 这里的分子同口径纳入 skipped/failed，否则百分比条前进但计数不动，看起来像卡死。
      const zoteroDone =
        (zotero.docs_processed ?? 0) + (zotero.docs_failed ?? 0) + (zotero.skipped_unchanged ?? 0);
      next.push({
        key: `zotero_sync:${zotero.job_id}`,
        kind: "zotero_sync",
        jobId: zotero.job_id,
        label: t("progress_dock_zotero"),
        sub: zotero.stage_label || zotero.stage || "",
        pct: pctOf(zotero.progress_percent),
        detail: `${zoteroDone}/${zotero.docs_total ?? 0} docs · +${zotero.new ?? 0} ~${zotero.changed ?? 0} · ${zotero.skipped_unchanged ?? 0} skipped`,
        status: zotero.status,
        active: zotero.status === "running",
        paused: false,
        recentError: zotero.recent_error || "",
        collection: "",
      });
    }
    if (notion) {
      if (notion.status !== "running") {
        const notifyKey = `${notion.job_id}:${notion.status}`;
        if (!notifiedNotionRef.current.has(notifyKey)) {
          notifiedNotionRef.current.add(notifyKey);
          if (notion.status === "success") announce(t("notion_sync_done"), "ok");
          else if (notion.status === "partial_failure") {
            announce(notion.recent_error || t("notion_sync_partial"), "error");
          } else if (notion.status === "error") {
            announce(notion.recent_error || t("notion_sync_failed"), "error");
          }
        }
      }
      const notionDone = notion.docs_processed ?? 0;
      const prunedBits = notion.tags_pruned ? ` · ${notion.tags_pruned} tags` : "";
      const notesBits = ` · ${notion.notes_marked ?? 0}/${notion.notes_scanned ?? 0} notes`;
      const requestBits = ` · ${notion.request_count ?? 0} requests`;
      const costBits = ` · ${(notion.elapsed_seconds ?? 0).toFixed(1)}s · ${notion.model_tokens ?? 0} tokens`;
      next.push({
        key: `notion_sync:${notion.job_id}`,
        kind: "notion_sync",
        jobId: notion.job_id,
        label: t("progress_dock_notion"),
        sub: notion.stage_label || notion.stage || "",
        pct: pctOf(notion.progress_percent),
        detail: `${notionDone}/${notion.docs_total ?? 0} docs · +${notion.docs_created ?? 0} ~${notion.docs_updated ?? 0} · ${notion.docs_archived ?? 0} arch${prunedBits}${notesBits}${requestBits}${costBits}`,
        status: notion.status,
        active: notion.status === "running",
        paused: false,
        recentError: notion.recent_error || "",
        collection: "",
      });
    }
    if (milvus) {
      next.push({
        key: `milvus_build:${milvus.job_id}`,
        kind: "milvus_build",
        jobId: milvus.job_id,
        label: t("progress_dock_milvus"),
        sub: milvus.stage_label || milvus.stage || "",
        pct: pctOf(milvus.progress_percent),
        detail: milvusDetail(milvus, t),
        status: milvus.status,
        active: milvus.status === "running",
        paused: false,
        recentError: milvus.recent_error || "",
        collection: "",
      });
    }
    if (graph) {
      const gpct =
        pctOf(graph.progress_percent) ??
        (graph.total_chunks && graph.total_chunks > 0
          ? Math.round(((graph.processed_chunks ?? 0) / graph.total_chunks) * 100)
          : null);
      next.push({
        key: `graph_build:${graph.job_id}`,
        kind: "graph_build",
        jobId: graph.job_id,
        label: t("progress_dock_graph"),
        sub: graph.progress_label || graph.stage || graph.collection || "",
        pct: gpct,
        detail:
          graph.processed_chunks != null && graph.total_chunks
            ? `${graph.processed_chunks}/${graph.total_chunks} chunks`
            : graph.collection || "",
        status: graph.status,
        active:
          ["queued", "running", "pause_requested", "paused", "waiting_agent"].includes(
            graph.status
          ) || !!graph.paused,
        paused: !!graph.paused,
        recentError: graph.recent_error || "",
        collection: graph.collection || "",
      });
    }
    if (ingest) {
      next.push({
        key: `ingest:${ingest.job_id}`,
        kind: "ingest",
        jobId: ingest.job_id,
        label: t("progress_dock_ingest"),
        sub: ingest.stage_label || ingest.stage || "",
        // 解析一篇 PDF 拿不到真实百分比：进行中只显示不确定进度条与「第 X/Y 步」。
        pct: ingest.status === "running" ? null : pctOf(ingest.progress_percent),
        detail: ingestDetail(ingest, t),
        status: ingest.status,
        active: ingest.status === "running",
        paused: false,
        recentError: ingest.recent_error || "",
        collection: "",
      });
    }

    if (vision) {
      if (vision.status !== "running") {
        const notifyKey = `${vision.job_id}:${vision.status}`;
        if (!notifiedVisionRef.current.has(notifyKey)) {
          notifiedVisionRef.current.add(notifyKey);
          const counts = { described: vision.described, failed: vision.failed };
          if (vision.status === "success") announce(t("vision_done", counts), "ok");
          else if (vision.status === "cancelled") announce(t("vision_cancelled", counts), "info");
          else announce(vision.recent_error || t("vision_failed", counts), "error");
        }
      }
      const done = vision.described + vision.failed + vision.skipped;
      next.push({
        key: `vision_build:${vision.job_id}`,
        kind: "vision_build",
        jobId: vision.job_id,
        label: t("progress_dock_vision"),
        sub: vision.current_figure
          ? `${vision.current_doc} · ${vision.current_figure}`
          : vision.collection || vision.model,
        pct: pctOf(vision.progress_percent),
        detail: `${done}/${vision.total_figures} figures${vision.failed ? ` · ${vision.failed} failed` : ""} · ${vision.model}`,
        status: vision.status === "cancelled" ? "success" : vision.status,
        active: vision.status === "running",
        paused: false,
        recentError: vision.recent_error || "",
        collection: vision.collection,
      });
    }

    publishOcrJob(ocr);
    if (ocr) {
      const mark = `${ocr.job_id}:${ocr.doc_id}:${ocr.status}`;
      if (mark !== ocrMarkRef.current) {
        ocrMarkRef.current = mark;
        notifyDocumentsChanged();
      }
      if (ocr.status !== "running" && !notifiedOcrRef.current.has(ocr.job_id)) {
        notifiedOcrRef.current.add(ocr.job_id);
        if (ocr.status === "success") announce(ocrDetail(ocr, t), "ok");
        else if (ocr.status === "cancelled") announce(t("ocr_stopped"), "info");
        else announce(ocr.recent_error || t("doclist_issue_ocr_failed"), "error");
      }
      next.push({
        key: `ocr:${ocr.job_id}`,
        kind: "ocr",
        jobId: ocr.job_id,
        label: t("progress_dock_ocr"),
        sub: ocr.title,
        pct: pctOf(ocr.progress_percent),
        detail: ocrDetail(ocr, t),
        status: ocr.status === "cancelled" ? "success" : ocr.status,
        active: ocr.status === "running",
        paused: false,
        recentError: ocr.recent_error || "",
        collection: "",
      });
    }

    anyActiveRef.current = next.some((j) => j.active);
    setJobs(next);
  }, [announce, t]);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function tick() {
      if (cancelled) return;
      try {
        await poll();
      } finally {
        if (!cancelled) {
          timer = setTimeout(tick, anyActiveRef.current ? POLL_ACTIVE_MS : POLL_IDLE_MS);
        }
      }
    }
    tick();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [poll]);

  return jobs;
}

// ─── 组件 ─────────────────────────────────────────────────────

export function ProgressDock() {
  const { t } = useContext(I18nContext);
  const { setView } = useConsole();
  const jobs = useProgressJobs();
  const [collapsed, setCollapsed] = useState(false);

  // 不提供手动关闭：面板只随后台任务存在与否自动出现/消失（任务达终态后由 /active 短暂展示再返回
  // null，见 api.get_active_zotero_sync_job），保证「任务成功后才结束」，用户只能收起/展开。
  if (jobs.length === 0) return null;

  return (
    <div
      className="fx-glass"
      style={{
        position: "fixed",
        bottom: 20,
        left: 20,
        zIndex: Z.progressDock,
        width: 300,
        borderRadius: "var(--radius-3xl)",
        padding: "10px 12px",
        boxShadow: "var(--shadow-pop)",
        border: "1px solid var(--border)",
        display: "flex",
        flexDirection: "column",
        gap: collapsed ? 0 : 8,
      }}
    >
      {/* header */}
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <button
          onClick={() => setCollapsed((v) => !v)}
          aria-label={collapsed ? t("progress_dock_expand") : t("progress_dock_collapse")}
          style={{
            background: "none", border: "none", cursor: "pointer",
            color: "var(--fg-muted)", fontSize: 11, lineHeight: 1, padding: 0,
            transform: collapsed ? "rotate(-90deg)" : "none", transition: "transform 0.15s",
          }}
        >
          ▼
        </button>
        <span style={{ fontSize: 12, fontWeight: 700, color: "var(--fg)", flex: 1 }}>
          {t("progress_dock_title")}
          <span style={{ marginLeft: 6, color: "var(--fg-muted)", fontWeight: 500 }}>
            ({jobs.length})
          </span>
        </span>
      </div>

      {/* rows */}
      {!collapsed &&
        jobs.map((job) => (
          <ProgressRow key={job.key} job={job} onGotoGraph={() => setView("flow")} />
        ))}

      <style>{`
        @keyframes progressDockPulse { 0%,100% { opacity: 1; } 50% { opacity: 0.35; } }
        @keyframes progressDockSlide { 0% { transform: translateX(-100%); } 100% { transform: translateX(340%); } }
      `}</style>
    </div>
  );
}

// ─── 单行 ─────────────────────────────────────────────────────

function ProgressRow({
  job,
  onGotoGraph,
}: {
  job: DockJob;
  onGotoGraph: () => void;
}) {
  const { t } = useContext(I18nContext);
  const { toast } = useToast();
  const [confirmingCancel, setConfirmingCancel] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const terminal = job.status === "error" || job.status === "partial_failure";
  const color = job.status === "error"
    ? "var(--danger)"
    : job.paused
    ? "var(--warn)"
    : terminal
    ? "var(--warn)"
    : "var(--accent)";

  async function handlePause() {
    try { await pauseBuildJob(job.jobId); } catch { /* ignore */ }
  }
  async function handleResume() {
    try { await resumeBuildJob(job.jobId); } catch { /* ignore */ }
  }
  async function handleCancelConfirmed() {
    setCancelling(true);
    try {
      await cancelBuildJob(job.jobId, true);
      toast(t("build_widget_cancel_success"), "ok");
    } catch (err) {
      toast(err instanceof Error ? err.message : t("build_widget_cancel_error"), "error");
    } finally {
      setCancelling(false);
      setConfirmingCancel(false);
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
        {job.active && !job.paused && (
          <span
            style={{
              width: 7, height: 7, borderRadius: "50%", background: color, flexShrink: 0,
              animation: "progressDockPulse 1.4s ease-in-out infinite",
            }}
          />
        )}
        <span style={{ fontSize: 11, fontWeight: 600, color: "var(--fg)" }}>{job.label}</span>
        <span
          style={{
            fontSize: 10, color: "var(--fg-muted)", flex: 1, overflow: "hidden",
            textOverflow: "ellipsis", whiteSpace: "nowrap",
          }}
          title={job.sub}
        >
          {job.sub}
        </span>
        {job.pct != null && (
          <span style={{ fontSize: 10, color: "var(--fg-muted)" }}>{job.pct}%</span>
        )}
      </div>

      <div style={{ height: 4, borderRadius: "var(--radius-pill)", background: "var(--border)", overflow: "hidden" }}>
        <div
          style={{
            height: "100%", width: job.pct != null ? `${job.pct}%` : "30%",
            background: color, borderRadius: "var(--radius-pill)", transition: "width 0.4s ease",
            opacity: job.pct != null ? 1 : 0.5,
            // 没有真实百分比时来回滑动，不假装停在某个数上。
            animation: job.pct == null && job.active ? "progressDockSlide 1.3s ease-in-out infinite" : undefined,
          }}
        />
      </div>

      {job.detail && (
        <span style={{ fontSize: 10, color: "var(--fg-subtle)" }}>{job.detail}</span>
      )}
      {job.recentError && (
        <span style={{ fontSize: 10, color: "var(--danger)", wordBreak: "break-word" }}>
          {job.recentError.slice(0, 120)}
        </span>
      )}

      {job.kind === "vision_build" && job.active && (
        <div style={{ display: "flex", gap: 6 }}>
          <RowButton
            onClick={async () => {
              setCancelling(true);
              try {
                await cancelVisionBuild();
                toast(t("vision_cancel_requested"), "info");
              } catch (err) {
                toast(err instanceof Error ? err.message : String(err), "error");
              } finally {
                setCancelling(false);
              }
            }}
            label={cancelling ? t("build_widget_cancelling") : t("btn_cancel")}
            disabled={cancelling}
          />
        </div>
      )}

      {job.kind === "graph_build" && job.active && confirmingCancel && (
        <div
          style={{
            fontSize: 10, color: "var(--fg-muted)", background: "var(--surface)",
            border: "1px solid var(--border)", borderRadius: 8, padding: "6px 8px",
            display: "flex", flexDirection: "column", gap: 6,
          }}
        >
          <span>{t("build_widget_cancel_confirm_body")}</span>
          <div style={{ display: "flex", gap: 6 }}>
            <RowButton
              onClick={handleCancelConfirmed}
              label={cancelling ? t("build_widget_cancelling") : t("build_widget_cancel_confirm_yes")}
              disabled={cancelling}
              primary
            />
            <RowButton
              onClick={() => setConfirmingCancel(false)}
              label={t("build_widget_cancel_confirm_no")}
              disabled={cancelling}
            />
          </div>
        </div>
      )}

      {job.kind === "graph_build" && !confirmingCancel && (
        <div style={{ display: "flex", gap: 6 }}>
          {job.active ? (
            <>
              {job.paused ? (
                <RowButton onClick={handleResume} label={t("build_widget_resume")} primary />
              ) : (
                <RowButton onClick={handlePause} label={t("build_widget_pause")} />
              )}
              <RowButton onClick={() => setConfirmingCancel(true)} label={t("build_widget_cancel")} />
            </>
          ) : (
            <RowButton onClick={onGotoGraph} label={t("build_widget_goto_graph")} />
          )}
        </div>
      )}
    </div>
  );
}
