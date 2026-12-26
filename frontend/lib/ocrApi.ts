/**
 * 扫描页 OCR 的进度接口（engine/documents/ocr_service.py）。
 *
 * 进度由左下角进度栏统一轮询，再经 `publishOcrJob` 分给文档列表的对应行：
 * 列表不另起轮询，识别期间也只有那一行重绘。
 */
import { useSyncExternalStore } from "react";
import { apiFetch } from "@/lib/api";

export interface OcrJob {
  job_id: string;
  status: "running" | "success" | "partial_failure" | "cancelled";
  doc_id: string;
  title: string;
  /** 当前这一篇已识别 / 需要识别的页数。 */
  done_pages: number;
  total_pages: number;
  waiting_docs: number;
  finished_docs: number;
  failed_docs: number;
  recognized_pages: number;
  progress_percent: number;
  recent_error: string;
}

/** 随 /api/documents 返回的识别状态；没有扫描页的文档为 null。 */
export interface OcrDocState {
  state: "running" | "queued" | "off" | "failed" | "done";
  done: number;
  total: number;
  /** 正文主要来自 OCR（至少一半的页是扫描页）。 */
  whole: boolean;
  /** state 为 failed 时的原因。 */
  error?: string;
}

export async function getActiveOcrJob(): Promise<OcrJob | null> {
  const res = await apiFetch<{ job: OcrJob | null }>("/api/documents/ocr/active", {
    timeoutMs: 4_000,
  });
  return res.job;
}

let current: OcrJob | null = null;
const listeners = new Set<() => void>();

export function publishOcrJob(job: OcrJob | null): void {
  current = job;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** 这篇文档正在识别时返回「已识别/总页数」，否则为 null。 */
export function useOcrProgress(docId: string): string | null {
  const snapshot = () =>
    current?.status === "running" && current.doc_id === docId
      ? `${current.done_pages}/${current.total_pages}`
      : null;
  return useSyncExternalStore(subscribe, snapshot, () => null);
}
