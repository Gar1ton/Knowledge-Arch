"use client";
import { useCallback, useState } from "react";
import type { I18nKey, TFunc } from "@/lib/i18n";
import type {
  AnswerScope, AskSource, ChatMessage, Collection, ExternalSummary,
  FullTextConfirmation, GraphBuildEstimate, ThinkingTrace,
} from "@/lib/api";

// ─── Types ────────────────────────────────────────────────────

export type RetrievalMode =
  | "default"
  | "enhanced"
  | "graph_mixed"
  | "graph_only"
  | "fulltext"
  | "deep_thinking";

// 默认档位：enhanced 不需要集合；模式失效时的回退与设置键高亮都以它为基准。
export const DEFAULT_MODE: RetrievalMode = "enhanced";

export interface Message {
  id?: number;
  role: "user" | "assistant";
  content: string;
  sources?: AskSource[];
  actualRetrievalMode?: string;
  thinkingTrace?: ThinkingTrace;
  answerNotice?: string;
  standaloneQuestion?: string;
  pinned?: boolean;
  /** 这一轮实际检索的范围；之后切换选中不改变它（旧记录没有）。 */
  scope?: AnswerScope;
  /** 3.0.0 联网补充摘要；只有打开开关时提问的回答才有。 */
  external?: ExternalSummary;
}

export interface GraphBuildDialogState {
  question: string;
  collection: string;
  scope: AnswerScope;
  reason: string;
  estimate?: GraphBuildEstimate;
  canBuild: boolean;
  building?: boolean;
}

export interface FullTextConfirmDialogState {
  question: string;
  mode: RetrievalMode;
  info: FullTextConfirmation;
  running?: boolean;
}

// ─── Helpers ──────────────────────────────────────────────────

/** 联网补充没有运行的原因：已知原因用文案，其余显示后端给的错误。 */
export function externalReason(ext: ExternalSummary, t: TFunc): string {
  if (ext.reason === "unsupported") return t("chat_external_unsupported");
  if (ext.reason === "no_tools") return t("chat_external_no_tools");
  if (ext.reason === "no_model") return t("chat_external_no_model");
  if (ext.reason === "mode") return t("chat_external_mode");
  return ext.error || ext.status;
}

export function retrievalModeLabel(
  mode: string | undefined,
  t: (key: I18nKey, vars?: Record<string, string | number>) => string,
): string {
  if (mode === "lightrag_only") return t("chat_retrieval_lightrag");
  if (mode === "milvus_lightrag") return t("chat_retrieval_milvus_lightrag");
  if (mode?.includes("lightrag")) return t("chat_retrieval_lightrag_mixed");
  if (mode === "sqlite_lexical") return t("chat_retrieval_lexical");
  if (mode === "none") return t("chat_retrieval_none");
  if (mode === "milvus_deep" || mode === "lexical_deep_fallback") return t("chat_retrieval_deep_mode");
  if (mode === "deep_degraded_to_default") return t("chat_retrieval_deep_degraded");
  if (mode === "enhanced_recall") return t("chat_retrieval_enhanced_mode");
  if (mode === "enhanced_degraded_to_default") return t("chat_retrieval_enhanced_degraded");
  // 缺这条会让全文检索的答案（以及历史回放）被兜底标成「Milvus 语义检索」。
  if (mode === "fulltext") return t("chat_retrieval_fulltext");
  return t("chat_retrieval_milvus");
}

export function scopeLabel(
  scope: AnswerScope,
  t: (key: I18nKey, vars?: Record<string, string | number>) => string,
): string {
  if (scope.doc_id) return scope.doc_title || t("panel_scope_document");
  return scope.collection || t("panel_all_collections");
}

/** 集合按树序展开（父在前、子缩进），供范围选择器列出。 */
export function collectionTree(list: Collection[]): { name: string; depth: number }[] {
  const keys = new Set(list.map((c) => c.coll_key || ""));
  const byParent: Record<string, Collection[]> = {};
  for (const c of list) {
    const parent = c.parent_key && keys.has(c.parent_key) ? c.parent_key : "";
    (byParent[parent] ||= []).push(c);
  }
  const out: { name: string; depth: number }[] = [];
  const seen = new Set<string>();
  const walk = (parent: string, depth: number) => {
    for (const c of (byParent[parent] ?? []).sort((a, b) => a.name.localeCompare(b.name))) {
      if (seen.has(c.name)) continue;
      seen.add(c.name);
      out.push({ name: c.name, depth });
      if (c.coll_key) walk(c.coll_key, depth + 1);
    }
  };
  walk("", 0);
  return out;
}

/** 范围菜单里的单篇文档项：小字说明（当前浏览 / 已选定）+ 文档标题。 */

export function formatDuration(seconds?: number | null): string {
  const total = Math.max(0, Math.round(seconds ?? 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}


export const CONV_KEY = "kr_conversation_id";

/** 聊天设置里记在本机的开关（重启应用后保持上次选择）。 */
export function useStoredToggle(key: string, fallback: boolean): [boolean, () => void] {
  const [value, setValue] = useState(() => {
    if (typeof window === "undefined") return fallback;
    try {
      const stored = localStorage.getItem(key);
      return stored === null ? fallback : stored === "1";
    } catch {
      return fallback;
    }
  });
  const toggle = useCallback(() => {
    setValue((current) => {
      const next = !current;
      try {
        localStorage.setItem(key, next ? "1" : "0");
      } catch {
        /* 存储不可用时只在本次会话生效 */
      }
      return next;
    });
  }, [key]);
  return [value, toggle];
}


export function getOrCreateConvId(): string {
  if (typeof window === "undefined") return crypto.randomUUID();
  const stored = localStorage.getItem(CONV_KEY);
  if (stored) return stored;
  const id = crypto.randomUUID();
  localStorage.setItem(CONV_KEY, id);
  return id;
}

/** ChatMessage（后端存库形态）→ Message（气泡渲染形态）；挂载加载历史与超时后补回答案共用。 */
export function chatMessagesToMessages(msgs: ChatMessage[]): Message[] {
  return msgs.map((m) => ({
    role: m.role as "user" | "assistant",
    content: m.content,
    sources: m.sources,
    actualRetrievalMode: m.retrieval_mode || undefined,
    id: m.id,
    pinned: Boolean(m.locked),
    thinkingTrace: m.meta?.thinking_trace ?? undefined,
    standaloneQuestion: m.meta?.standalone_question || undefined,
    scope: m.meta?.scope ?? undefined,
    external: m.meta?.external ?? undefined,
  }));
}

