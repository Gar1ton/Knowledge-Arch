"use client";
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@/components/ds/Badge";
import { Button } from "@/components/ds/Button";
import { Icon } from "@/components/ds/Icon";
import { IconButton } from "@/components/ds/IconButton";
import { Tooltip } from "@/components/ds/Tooltip";
import { Popover } from "@/components/ds/Popover";
import { Z } from "@/lib/zLayers";
import { useConsole } from "@/lib/ConsoleContext";
import { useToast } from "@/components/ui/Toast";
import { useI18n } from "@/lib/i18n";
import { useAskModes } from "@/lib/askModes";
import { notifyAskSent } from "@/lib/tour";
import { FullTextConfirmDialog } from "@/components/panels/FullTextConfirmDialog";
import {
  AnswerScope, AskResult, ApiError, AskTaskTimeoutError,
  ChatMessage, FullTextConfirmation, GraphBuildEstimate,
  ask, buildGraph, estimateGraphBuild,
  getChatHistory, clearChatHistory, lockChatAnswer,
  createDocumentNote, createCollectionNote,
  getAskProgress, getDocument, waitForLateAskAnswer, type LiveProgressDetail,
  getEffectiveConfig, getLightRAGReadiness, listCollections, pushNotionNote,
} from "@/lib/api";
import { GraphBuildDialog } from "./GraphBuildDialog";
import { MessageBubble } from "./MessageBubble";
import { LiveThinkingView, ScopeDocOption } from "./ThinkingTrace";
import {
  CONV_KEY, DEFAULT_MODE, chatMessagesToMessages, collectionTree,
  getOrCreateConvId, scopeLabel, useStoredToggle,
  type FullTextConfirmDialogState, type GraphBuildDialogState,
  type Message, type RetrievalMode,
} from "./types";

function ToggleRow({ label, hint, on, onToggle }: { label: string; hint?: string; on: boolean; onToggle: () => void }) {
  return (
    <div
      role="switch"
      aria-checked={on}
      title={hint}
      onClick={onToggle}
      style={{
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
        padding: "6px 8px",
        cursor: "pointer",
        borderTop: "1px solid var(--border)",
        fontSize: 12,
        color: "var(--fg)",
      }}
    >
      <span>{label}</span>
      <div
        style={{
          width: 28,
          height: 16,
          borderRadius: 8,
          background: on ? "var(--accent)" : "var(--border-strong)",
          position: "relative",
          transition: "background .15s",
          flexShrink: 0,
        }}
      >
        <div
          style={{
            position: "absolute",
            top: 2,
            left: on ? 12 : 2,
            width: 12,
            height: 12,
            borderRadius: "50%",
            background: "white",
            transition: "left .15s",
          }}
        />
      </div>
    </div>
  );
}


export function ChatPanel({ width }: { width?: number }) {
  const { selectedCollection, selectedDocId, jumpToCitation } = useConsole();
  const { t } = useI18n();
  const { toast } = useToast();
  const scrollRef = useRef<HTMLDivElement>(null);
  const historyLoadedRef = useRef<string | null>(null);
  const settingsRef = useRef<HTMLDivElement>(null);
  const scopeRef = useRef<HTMLButtonElement>(null);

  // Collection name (strip prefix)
  const collectionName = selectedCollection
    ? selectedCollection.replace(/^(z:|l:|lr:)/, "")
    : null;

  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  // 聊天自己的知识范围（集合名，null = 全部集合）：范围标签里可直接切换；
  // 空闲时跟随左侧点选的集合，回答进行中不跟——那一轮的范围已锁定在 pendingScope。
  const [chatCollection, setChatCollection] = useState<string | null>(null);
  const [pendingScope, setPendingScope] = useState<AnswerScope | null>(null);
  const [showScopeMenu, setShowScopeMenu] = useState(false);
  const [scopeCollections, setScopeCollections] = useState<{ name: string; depth: number }[]>([]);
  // 聊天所选集合的图谱是否可用于检索：图谱档位只在就绪时可选（以前靠左侧 LightRAG 区的 lr: 前缀）。
  const [graphReadiness, setGraphReadiness] = useState<{ collection: string; ready: boolean } | null>(null);
  const loadingRef = useRef(false);
  useEffect(() => {
    loadingRef.current = loading;
  }, [loading]);
  useEffect(() => {
    if (!loadingRef.current) setChatCollection(collectionName);
  }, [collectionName]);
  // 深度思考进行中的实时推演详情（轮询 /api/ask/progress 增量更新）。
  const [liveProgress, setLiveProgress] = useState<LiveProgressDetail | null>(null);
  const liveTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  // 进行中的提问（请求本身 + 超时后的补轮询）→ 所属会话；清空聊天时全部中止。
  const askAbortsRef = useRef(new Map<AbortController, string>());
  const [retrievalMode, setRetrievalMode] = useState<RetrievalMode>(DEFAULT_MODE);
  const personaEnabled = false;
  const [useEnglishRetrieval, toggleEnglishRetrieval] = useStoredToggle("ka-chat-english-retrieval", true);
  const [useContext, toggleUseContext] = useStoredToggle("ka-chat-use-context", true);
  const [showRewrite, toggleShowRewrite] = useStoredToggle("ka-chat-show-rewrite", true);
  const [modelThinking, toggleModelThinking] = useStoredToggle("ka-chat-model-thinking", true);
  // 3.0.0 联网补充：只在打开时查外部文献；开关跟着对话走，新对话默认关（用户 11-20 选 C）。
  // 尚无 conversation_id 时记为 "pending"，第一条回答到达后改记该对话。
  const { setSourcePanel } = useConsole();
  const [externalFor, setExternalFor] = useState<string | null>(null);
  const externalOn = externalFor !== null && (externalFor === "pending" || externalFor === conversationId);
  const [answerLanguage, setAnswerLanguage] = useState<"auto" | "zh" | "en">("auto");
  const [showSettings, setShowSettings] = useState(false);
  const [graphBuildDialog, setGraphBuildDialog] = useState<GraphBuildDialogState | null>(null);
  const [fullTextDialog, setFullTextDialog] = useState<FullTextConfirmDialogState | null>(null);
  const [notionEnabled, setNotionEnabled] = useState(false);
  const [docInfo, setDocInfo] = useState<{ id: string; title: string } | null>(null);
  useEffect(() => {
    if (!selectedDocId) return;
    let alive = true;
    getDocument(selectedDocId)
      .then((doc) => {
        if (alive) setDocInfo({ id: doc.doc_id, title: doc.title || doc.filename || "" });
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [selectedDocId]);
  // 选中文档时显示标题（内部 ID 形如 LOCAL_<item>_<attachment>，对用户没有意义）。
  const docTitle = docInfo && docInfo.id === selectedDocId ? docInfo.title : "";
  // 范围菜单里点「当前浏览的文档」时钉住的那一篇：是一次性的切换，之后中间换文档、左侧点集合都不改它，
  // 直到在范围菜单里另选（集合，或再点一次换成新打开的文档）。
  const [pinnedDoc, setPinnedDoc] = useState<{ id: string; title: string } | null>(null);
  // 卸载时兜底清除轮询定时器，避免组件被销毁后仍在轮询。
  useEffect(
    () => () => {
      if (liveTimerRef.current) clearInterval(liveTimerRef.current);
    },
    [],
  );

  useEffect(() => {
    const cid = getOrCreateConvId();
    setConversationId(cid);
  }, []);

  // askAI 的中英文开关与后端 ask.answer_language 是同一参数：挂载时以配置项为初值，保持前后端一致。
  useEffect(() => {
    let cancelled = false;
    getEffectiveConfig()
      .then((cfg) => {
        const lang = (cfg.ask as { answer_language?: string } | undefined)?.answer_language;
        if (!cancelled && (lang === "auto" || lang === "zh" || lang === "en")) {
          setAnswerLanguage(lang);
        }
        const ns = (cfg.notion_sync as { enabled?: boolean } | undefined)?.enabled;
        if (!cancelled) setNotionEnabled(Boolean(ns));
      })
      .catch(() => {
        /* 配置不可用时保持默认 auto，不打断聊天 */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!conversationId || historyLoadedRef.current === conversationId) return;
    historyLoadedRef.current = conversationId;
    getChatHistory(conversationId)
      .then((msgs: ChatMessage[]) => {
        if (msgs.length === 0) return;
        setMessages(chatMessagesToMessages(msgs));
      })
      .catch(() => {});
  }, [conversationId]);


  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages]);

  // 换集合或打开查询设置时现查图谱就绪度（建图可能刚在左侧完成）。
  useEffect(() => {
    if (!chatCollection) return;
    let alive = true;
    getLightRAGReadiness(chatCollection)
      .then((r) => {
        if (alive) setGraphReadiness({ collection: chatCollection, ready: r.ready });
      })
      .catch(() => {
        if (alive) setGraphReadiness({ collection: chatCollection, ready: false });
      });
    return () => {
      alive = false;
    };
  }, [chatCollection, showSettings]);
  // 这个集合的图谱已确认就绪（选项置灰用它；自动切回默认用下面的「确认没就绪」）。
  const graphConfirmedReady = Boolean(
    chatCollection && graphReadiness?.collection === chatCollection && graphReadiness.ready,
  );
  const graphKnownNotReady = Boolean(
    chatCollection && graphReadiness?.collection === chatCollection && !graphReadiness.ready,
  );
  // 全文模式读的文档：钉住的那篇优先，否则是中间正在打开的。
  const fulltextDocId = pinnedDoc?.id ?? selectedDocId;

  // 各模式能做什么来自后端能力表（lib/askModes，后端 retrieval_modes.MODES）：这里只照表判断，
  // 不按模式名写规则。表还没取到时 askModes 为空：不自动改用户的选择，选项里除默认档位外先置灰。
  const askModes = useAskModes();
  const needsDoc = (m: RetrievalMode) => askModes[m]?.needs_doc === true;
  const modeBlocked = useCallback(
    (m: RetrievalMode, graphOk: boolean) => {
      const spec = askModes[m];
      if (!spec) return false;
      return (
        (spec.needs_doc && !fulltextDocId) ||
        (!spec.single_doc && Boolean(pinnedDoc)) ||
        (spec.needs_collection && !chatCollection) ||
        (spec.uses_graph && !graphOk)
      );
    },
    [askModes, fulltextDocId, pinnedDoc, chatCollection],
  );

  useEffect(() => {
    if (loading) return; // 进行中的那一轮已锁定范围与模式
    // 当前模式在现在的范围下用不了（全文没有文档、图谱钉了单篇或没选集合、图谱确认没建好）：切回默认档位。
    if (retrievalMode !== DEFAULT_MODE && modeBlocked(retrievalMode, !graphKnownNotReady)) {
      setRetrievalMode(DEFAULT_MODE);
    }
  }, [retrievalMode, loading, graphKnownNotReady, modeBlocked]);

  // 范围选择器打开时现取集合列表（改名 / 新建后不必刷新页面）。
  useEffect(() => {
    if (!showScopeMenu) return;
    let alive = true;
    listCollections()
      .then((list) => {
        if (alive) setScopeCollections(collectionTree(list.filter((c) => !c.is_system)));
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [showScopeMenu]);

  function pickScope(name: string | null) {
    setShowScopeMenu(false);
    setPinnedDoc(null);
    setChatCollection(name);
    // 全文模式的范围是文档；选了集合就是要按集合问，切回默认档位。
    if (needsDoc(retrievalMode)) setRetrievalMode(DEFAULT_MODE);
  }

  // 钉住这一刻中间打开的文档（标题未取到时按「当前文档」显示）。
  function pickViewingDoc() {
    setShowScopeMenu(false);
    if (selectedDocId) setPinnedDoc({ id: selectedDocId, title: docTitle });
  }

  function handleCite(msg: Message, n: number) {
    const src = msg.sources?.find((s) => s.n === n);
    if (!src) return;
    if (src.origin === "external") {
      // 外部文献没有库内原文可跳：打开这次联网补充的来源栏并选中它。
      if (src.capture_id) setSourcePanel({ captureId: src.capture_id, focus: src.source_id });
      return;
    }
    const bbox = src.metadata?.figure_bbox;
    jumpToCitation({
      docId: src.doc_id,
      chunkId: src.chunk_id,
      text: src.text,
      pages: src.pages,
      kind: src.metadata?.chunk_kind,
      bbox: Array.isArray(bbox) ? bbox.map(Number) : null,
    });
  }

  async function handlePin(index: number) {
    const current = messages[index];
    const nextPinned = !current?.pinned;
    setMessages((prev) => prev.map((m, i) => (i === index ? { ...m, pinned: nextPinned } : m)));
    if (!conversationId) return;
    try {
      const updated = await lockChatAnswer(conversationId, index, nextPinned);
      setMessages((prev) =>
        prev.map((m, i) => (i === index ? { ...m, id: updated.id, pinned: Boolean(updated.locked) } : m)),
      );
    } catch (err) {
      setMessages((prev) => prev.map((m, i) => (i === index ? { ...m, pinned: !nextPinned } : m)));
      toast(err instanceof ApiError ? err.message : t("error_generic"), "error");
    }
  }

  async function handleSaveNote(msg: Message) {
    const body = msg.content.replace(/\*\*/g, "").replace(/\[\d+\]/g, "").slice(0, 200);
    const options = {
      linked: true,
      source: "chat",
      chat_conversation_id: conversationId ?? undefined,
      chat_message_id: msg.id,
    };
    // 笔记挂到这条回答所属的范围；全部集合的回答与旧记录沿用当前选中。
    const noteDocId = msg.scope?.doc_id || (msg.scope?.collection ? null : selectedDocId);
    const noteCollection = msg.scope?.collection || collectionName;
    try {
      if (noteDocId) {
        await createDocumentNote(noteDocId, body, options);
      } else if (noteCollection) {
        await createCollectionNote(noteCollection, body, options);
      } else {
        throw new Error("no active note scope");
      }
      toast(t("chat_note_saved"), "ok");
      return;
    } catch {
      /* local fallback below */
    }
    const key = `kr_notes_${noteCollection ?? "global"}`;
    const existing = JSON.parse(localStorage.getItem(key) ?? "[]") as string[];
    localStorage.setItem(key, JSON.stringify([...existing, body]));
    toast(t("chat_note_saved"), "ok");
  }

  async function handlePushNotion(msg: Message, index: number) {
    // 取该回答对应的上一条用户提问作为标题；引用取 sources 的 doc_id（去重）。
    const prev = messages[index - 1];
    const title = prev && prev.role === "user" ? prev.content.slice(0, 60) : "";
    const citations = Array.from(
      new Set((msg.sources ?? []).map((s) => s.doc_id).filter(Boolean)),
    );
    try {
      const res = await pushNotionNote({
        content: msg.content,
        title,
        citations,
        source: "ask",
      });
      if (res.status === "success") {
        toast(t("chat_notion_pushed"), "ok");
      } else if (res.status === "disabled") {
        toast(t("chat_notion_disabled"), "error");
      } else {
        toast(res.message || t("chat_notion_push_failed"), "error");
      }
    } catch (e) {
      toast(e instanceof Error ? e.message : t("chat_notion_push_failed"), "error");
    }
  }

  function clearChat() {
    // 进行中的回答一并打断：中止请求与补轮询、停进度轮询、恢复发送键；
    // 后端任务由 DELETE /api/chat/history 取消，不会再把问答写回。
    const pending = askAbortsRef.current;
    const interrupted = pending.size > 0;
    const cids = new Set(pending.values());
    if (conversationId) cids.add(conversationId);
    pending.forEach((_cid, controller) => controller.abort());
    pending.clear();
    if (liveTimerRef.current) {
      clearInterval(liveTimerRef.current);
      liveTimerRef.current = null;
    }
    setLiveProgress(null);
    setLoading(false);
    setPendingScope(null);
    setExternalFor(null);
    setMessages((prev) => prev.filter((m) => m.pinned));
    Promise.all([...cids].map((c) => clearChatHistory(c, true).catch(() => false))).then((r) => {
      if (interrupted || r.some(Boolean)) toast(t("chat_ask_cancelled"), "info");
    });
  }

  async function submitQuestion(
    question: string,
    mode: RetrievalMode,
    appendUser: boolean,
    confirmed = false,
    scopeOverride?: AnswerScope,
  ) {
    if (loading) return;
    if (needsDoc(mode) && !fulltextDocId) {
      toast(t("chat_fulltext_requires_doc"), "info");
      return;
    }
    // 发送这一刻定下本轮范围：之后左侧 / 中间怎么切，这一轮都按它检索、按它标注。
    // 钉住了文档就按那一篇（各档位都是）；否则全文模式按打开的文档，其余按聊天所选集合。
    const scope: AnswerScope =
      scopeOverride ??
      (pinnedDoc
        ? { collection: "", doc_id: pinnedDoc.id, doc_title: pinnedDoc.title }
        : needsDoc(mode) && selectedDocId
          ? { collection: chatCollection ?? "", doc_id: selectedDocId, doc_title: docTitle }
          : { collection: chatCollection ?? "" });
    if (appendUser) {
      setInput("");
      setMessages((prev) => [...prev, { role: "user", content: question, scope }]);
    }
    setLoading(true);
    loadingRef.current = true;
    setPendingScope(scope);
    // 预生成 conversation_id：首条消息时前端也能在请求进行中轮询进度（否则拿不到 cid 无法轮询）。
    const cid =
      conversationId ??
      (typeof crypto !== "undefined" && crypto.randomUUID
        ? crypto.randomUUID()
        : `conv-${Date.now()}`);
    // deep thinking / enhanced 有阶段 detail；进行中每 ~600ms 轮询，渲染实时推演视图。
    setLiveProgress(null);
    if (mode === "deep_thinking" || mode === "enhanced") {
      liveTimerRef.current = setInterval(async () => {
        const p = await getAskProgress(cid);
        if (p?.detail) setLiveProgress(p.detail);
      }, 600);
    }
    const stopPolling = () => {
      if (liveTimerRef.current) {
        clearInterval(liveTimerRef.current);
        liveTimerRef.current = null;
      }
    };
    const abort = new AbortController();
    askAbortsRef.current.set(abort, cid);
    let recovering = false;
    try {
      const result: AskResult = await ask({
        question,
        collection: scope.collection || null,
        // 全文模式读这篇；其他档位后端按这篇限定检索（图谱档位在单篇范围下不可选）。
        doc_id: scope.doc_id ?? null,
        top_k: 6,
        conversation_id: cid,
        persona_enabled: personaEnabled,
        retrieval_mode: mode,
        use_english_retrieval: useEnglishRetrieval,
        use_context: useContext,
        model_thinking: modelThinking,
        answer_language: answerLanguage,
        confirmed,
        external: externalOn,
        signal: abort.signal,
      });
      if (abort.signal.aborted) return; // 清空聊天时答案恰好到达：已放弃，不再渲染
      setFullTextDialog(null);
      setConversationId(result.conversation_id);
      if (typeof window !== "undefined") localStorage.setItem(CONV_KEY, result.conversation_id);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: result.answer,
          sources: result.sources,
          actualRetrievalMode: result.actual_retrieval_mode,
          thinkingTrace: result.thinking_trace ?? undefined,
          answerNotice: result.answer_notice || undefined,
          standaloneQuestion: result.standalone_question || undefined,
          scope: result.scope ?? scope,
          external: result.external ?? undefined,
        },
      ]);
      if (externalFor === "pending") setExternalFor(result.conversation_id);
    } catch (err) {
      // 被清空聊天中断（本页中止，或后端已取消任务）：不是错误，不提示。
      if (abort.signal.aborted || (err instanceof ApiError && err.body?.status === "ask_cancelled")) {
        return;
      }
      // 按后端返回的状态处理，不再按模式名判断。
      if (
        err instanceof ApiError &&
        (err.body?.status === "lightrag_not_ready" || err.body?.status === "graph_mixed_failed" || err.body?.status === "graph_only_failed") &&
        scope.collection
      ) {
        let estimate: GraphBuildEstimate | undefined;
        const canBuild = err.body.build_available === true;
        if (canBuild) {
          try { estimate = await estimateGraphBuild(scope.collection); } catch { /* ignore */ }
        }
        setGraphBuildDialog({ question, collection: scope.collection, scope, reason: err.message, estimate, canBuild });
      } else if (
        err instanceof ApiError &&
        err.body?.status === "fulltext_confirmation_required"
      ) {
        // 409 = 后端在问「这篇有 N 字符，确定要整篇送进去吗」。此刻后端尚未调用 LLM、
        // 也没写任何 chat_history，用户确认后原样重发即可，不是续跑。
        setFullTextDialog({
          question,
          mode,
          info: err.body as unknown as FullTextConfirmation,
        });
      } else if (err instanceof AskTaskTimeoutError || (err instanceof ApiError && err.timedOut)) {
        // 后端 task_timeout_seconds 到点，或前端自己先放弃等待：请求没有失败，任务仍在
        // 后台跑并会正常写库——转入补轮询找回迟到的答案，而不是弹错误后直接放弃。
        const recoverCid = err instanceof AskTaskTimeoutError ? err.conversationId : cid;
        toast(t("chat_ask_still_running"), "info");
        setConversationId(recoverCid);
        if (typeof window !== "undefined") localStorage.setItem(CONV_KEY, recoverCid);
        recovering = true;
        askAbortsRef.current.set(abort, recoverCid);
        waitForLateAskAnswer(recoverCid, { signal: abort.signal })
          .then((history) => {
            if (abort.signal.aborted) return;
            if (history) {
              setMessages(chatMessagesToMessages(history));
              toast(t("chat_ask_recovered"), "ok");
            } else {
              toast(t("chat_ask_recover_failed"), "info");
            }
          })
          .catch(() => {})
          .finally(() => askAbortsRef.current.delete(abort));
      } else {
        toast(err instanceof ApiError ? err.message : t("error_generic"), "error");
      }
    } finally {
      if (!recovering) askAbortsRef.current.delete(abort);
      // 被清空中断时 clearChat 已复位这些状态，且可能已开始下一次提问，不能再动它们。
      if (!abort.signal.aborted) {
        stopPolling();
        setLiveProgress(null);
        setLoading(false);
        loadingRef.current = false;
        setPendingScope(null);
      }
      // 已确认的那次重发无论成败都要收起确认框，否则失败时它会永远停在 loading 态。
      // 刚被 409 打开的（running 未置位）不受影响。
      setFullTextDialog((prev) => (prev?.running ? null : prev));
    }
  }

  async function handleSend(e: React.FormEvent) {
    e.preventDefault();
    if (!input.trim() || loading) return;
    notifyAskSent();
    await submitQuestion(input.trim(), retrievalMode, true);
  }

  async function handleGraphFallback() {
    if (!graphBuildDialog) return;
    const pending = graphBuildDialog;
    setGraphBuildDialog(null);
    await submitQuestion(pending.question, "default", false, false, pending.scope);
  }

  async function handleGraphBuild() {
    if (!graphBuildDialog?.estimate) return;
    const pending = graphBuildDialog;
    setGraphBuildDialog({ ...pending, building: true });
    try {
      await buildGraph(pending.collection);
      setGraphBuildDialog(null);
      toast(t("chat_build_started_file_panel"), "ok");
    } catch (err) {
      setGraphBuildDialog((cur) =>
        cur ? { ...cur, building: false, reason: err instanceof Error ? err.message : t("error_generic") } : cur,
      );
    }
  }

  // 范围标签显示的就是这次提问实际用的范围：进行中显示锁定的那一轮；空闲时是钉住的文档，
  // 或全文模式下的当前文档（标题，不是内部 ID），其余是聊天自己选的集合。
  const isGraphMode = askModes[retrievalMode]?.uses_graph === true;
  // 这个模式不联网补充（能力表 supports_external=False）：开关变暗并说明，后端也会在回答下写明原因。
  const externalSkipped = askModes[retrievalMode]?.supports_external === false;
  const shownScope: AnswerScope =
    loading && pendingScope
      ? pendingScope
      : pinnedDoc
        ? { collection: "", doc_id: pinnedDoc.id, doc_title: pinnedDoc.title }
        : needsDoc(retrievalMode) && selectedDocId
          ? { collection: chatCollection ?? "", doc_id: selectedDocId, doc_title: docTitle }
          : { collection: chatCollection ?? "" };
  const contextTone = shownScope.doc_id ? "info" : isGraphMode ? "violet" : "accent";
  const contextIcon = shownScope.doc_id ? "file" : isGraphMode ? "graph" : "folder";
  const contextLabel = scopeLabel(shownScope, t);
  const graphHint = pinnedDoc
    ? t("chat_graph_single_doc")
    : graphKnownNotReady
      ? t("chat_graph_not_ready", { collection: chatCollection ?? "" })
      : undefined;

  return (
    <section
      style={{
        width: width ?? "var(--chat-w)",
        flexShrink: 0,
        display: "flex",
        flexDirection: "column",
        minHeight: 0,
        background: "var(--surface)",
        border: "1px solid var(--border)",
        borderRadius: "var(--radius-2xl)",
        boxShadow: "var(--shadow-card)",
        overflow: "hidden",
      }}
    >
      {graphBuildDialog && (
        <GraphBuildDialog
          state={graphBuildDialog}
          onBuild={handleGraphBuild}
          onFallback={handleGraphFallback}
          onCancel={() => setGraphBuildDialog(null)}
        />
      )}

      {fullTextDialog && (
        <FullTextConfirmDialog
          info={fullTextDialog.info}
          running={fullTextDialog.running}
          onConfirm={() => {
            setFullTextDialog((prev) => (prev ? { ...prev, running: true } : prev));
            void submitQuestion(fullTextDialog.question, fullTextDialog.mode, false, true);
          }}
          onCancel={() => setFullTextDialog(null)}
        />
      )}

      {/* Header */}
      <header
        style={{
          height: 38,
          flexShrink: 0,
          display: "flex",
          alignItems: "center",
          gap: 6,
          padding: "0 8px 0 13px",
          borderBottom: "1px solid var(--border)",
        }}
      >
        <Icon name="sparkle" size={15} style={{ color: "var(--accent)" }} />
        <span style={{ flex: 1, fontSize: 12.5, fontWeight: 650, color: "var(--heading)" }}>
          {t("panel_chat")}
        </span>
        <IconButton name="trash" label={t("chat_clear_history")} onClick={clearChat} />
      </header>

      {/* Messages */}
      <div ref={scrollRef} style={{ flex: 1, minHeight: 0, overflow: "auto", padding: "14px 12px" }}>
        {messages.length === 0 ? (
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              height: "100%",
              gap: 8,
              textAlign: "center",
              color: "var(--fg-subtle)",
              fontSize: 12,
              padding: "40px 20px",
            }}
          >
            <Icon name="sparkle" size={28} style={{ color: "var(--accent)", opacity: 0.6 }} />
            <span>{t("ask_empty_title")}</span>
          </div>
        ) : (
          messages.map((msg, i) => (
            <MessageBubble
              key={i}
              msg={msg}
              onCite={(n) => handleCite(msg, n)}
              onOpenSources={(captureId) => setSourcePanel({ captureId })}
              onPin={() => handlePin(i)}
              onSaveNote={() => handleSaveNote(msg)}
              onPushNotion={() => handlePushNotion(msg, i)}
              notionEnabled={notionEnabled && msg.role === "assistant"}
              showRewrite={showRewrite}
            />
          ))
        )}
        {loading && (
          <div
            style={{
              display: "flex",
              gap: 8,
              padding: "6px 0",
              color: "var(--fg-muted)",
              fontSize: 12,
              alignItems: "flex-start",
            }}
          >
            <span
              style={{
                width: 12,
                height: 12,
                border: "2px solid var(--accent)",
                borderTopColor: "transparent",
                borderRadius: "50%",
                animation: "spin 0.6s linear infinite",
                flexShrink: 0,
                marginTop: 1,
              }}
            />
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ marginBottom: liveProgress ? 6 : 0 }}>{t("ask_thinking")}</div>
              {liveProgress && <LiveThinkingView detail={liveProgress} t={t} />}
            </div>
          </div>
        )}
      </div>

      {/* Composer */}
      <div
        style={{
          flexShrink: 0,
          padding: "8px 12px 12px",
          borderTop: "1px solid var(--border)",
        }}
      >
        {/* Context chip */}
        <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 7 }}>
          <span style={{ fontSize: 10.5, color: "var(--fg-subtle)" }}>{t("panel_scope")}</span>
          <button
            ref={scopeRef}
            type="button"
            data-testid="chat-scope"
            disabled={loading}
            aria-haspopup="listbox"
            aria-expanded={showScopeMenu}
            title={loading ? t("chat_scope_locked") : t("chat_scope_pick")}
            onClick={() => setShowScopeMenu((v) => !v)}
            style={{
              background: "transparent",
              border: "none",
              padding: 0,
              cursor: loading ? "default" : "pointer",
              minWidth: 0,
            }}
          >
            <Badge tone={contextTone}>
              <Icon name={loading ? "clock" : contextIcon} size={10} />{" "}
              <span
                title={contextLabel}
                style={{
                  maxWidth: 220,
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  display: "inline-block",
                  verticalAlign: "bottom",
                }}
              >
                {contextLabel}
              </span>
              {!loading && <span style={{ marginLeft: 3, fontSize: 9 }}>▾</span>}
            </Badge>
          </button>
          <Popover
            open={showScopeMenu && !loading}
            anchorRef={scopeRef}
            side="top"
            align="start"
            gap={6}
            zIndex={Z.dropdown}
            onClose={() => setShowScopeMenu(false)}
          >
            <div
              role="listbox"
              style={{
                background: "var(--surface)",
                border: "1px solid var(--border)",
                borderRadius: 12,
                padding: 6,
                boxShadow: "var(--shadow-pop)",
                minWidth: 220,
                maxWidth: 320,
                maxHeight: 320,
                overflow: "auto",
              }}
            >
              {needsDoc(retrievalMode) && !pinnedDoc && (
                <div style={{ fontSize: 10.5, lineHeight: 1.5, color: "var(--fg-subtle)", padding: "4px 8px 6px" }}>
                  {t("chat_scope_fulltext_hint")}
                </div>
              )}
              {(selectedDocId || pinnedDoc) && (
                <div style={{ borderBottom: "1px solid var(--border)", paddingBottom: 4, marginBottom: 4 }}>
                  {pinnedDoc && pinnedDoc.id !== selectedDocId && (
                    <ScopeDocOption
                      label={t("chat_scope_pinned_doc")}
                      title={pinnedDoc.title || t("panel_scope_document")}
                      selected
                      onClick={() => setShowScopeMenu(false)}
                    />
                  )}
                  {selectedDocId && (
                    <ScopeDocOption
                      label={t("chat_scope_viewing_doc")}
                      title={docTitle || t("panel_scope_document")}
                      selected={pinnedDoc?.id === selectedDocId}
                      onClick={pickViewingDoc}
                    />
                  )}
                  <div style={{ fontSize: 10.5, lineHeight: 1.5, color: "var(--fg-subtle)", padding: "2px 8px 4px" }}>
                    {t("chat_scope_doc_hint")}
                  </div>
                </div>
              )}
              {[{ name: null as string | null, depth: 0 }, ...scopeCollections].map(({ name, depth }) => {
                const selected = !pinnedDoc && !needsDoc(retrievalMode) && chatCollection === name;
                return (
                  <button
                    key={name ?? "__all__"}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    onClick={() => pickScope(name)}
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 6,
                      width: "100%",
                      padding: "6px 8px",
                      paddingLeft: 8 + depth * 12,
                      borderRadius: "var(--radius-md)",
                      background: selected ? "var(--accent-soft)" : "transparent",
                      border: "none",
                      cursor: "pointer",
                      textAlign: "left",
                      fontSize: 12,
                      color: "var(--fg)",
                    }}
                  >
                    <Icon name="folder" size={11} />
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {name ?? t("panel_all_collections")}
                    </span>
                  </button>
                );
              })}
            </div>
          </Popover>
        </div>

        <form onSubmit={handleSend}>
          <div
            data-tour="ask"
            className={[
              "ask-card",
              chatCollection ? "ask-card--collection" : "",
              loading ? "ask-card--loading" : "",
            ].filter(Boolean).join(" ")}
            style={{ padding: 8 }}
          >
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  handleSend(e as unknown as React.FormEvent);
                }
              }}
              placeholder={t("ask_placeholder")}
              rows={2}
              style={{
                width: "100%",
                resize: "none",
                border: "none",
                outline: "none",
                background: "transparent",
                fontSize: 12.5,
                lineHeight: 1.55,
                fontFamily: "var(--font-sans)",
                color: "var(--fg)",
                padding: "2px 4px",
                boxShadow: "none",
              }}
            />
            <div style={{ display: "flex", alignItems: "center", gap: 6, marginTop: 4 }}>
              {/* Settings popover */}
              <div ref={settingsRef} style={{ position: "relative" }}>
                <IconButton
                  name="settings"
                  label={t("chat_settings_label")}
                  active={personaEnabled || retrievalMode !== DEFAULT_MODE || !modelThinking || showSettings}
                  onClick={() => setShowSettings((v) => !v)}
                />
                <Popover
                  open={showSettings}
                  anchorRef={settingsRef}
                  side="top"
                  align="start"
                  gap={8}
                  zIndex={Z.dropdown}
                  onClose={() => setShowSettings(false)}
                >
                  <div
                    style={{
                      background: "var(--surface)",
                      border: "1px solid var(--border)",
                      borderRadius: 12,
                      padding: "8px 6px",
                      boxShadow: "var(--shadow-pop)",
                      minWidth: 220,
                    }}
                  >
                    <div
                      style={{
                        fontSize: 10,
                        fontWeight: 700,
                        letterSpacing: ".06em",
                        textTransform: "uppercase",
                        color: "var(--fg-subtle)",
                        padding: "2px 8px 6px",
                      }}
                    >
                      {t("chat_settings_title")}
                    </div>
                    {/* Retrieval mode */}
                    <div style={{ padding: "4px 8px 6px" }}>
                      {(
                        [
                          { value: "default" as RetrievalMode,        label: t("chat_retrieval_semantic"), desc: t("chat_retrieval_semantic_desc") },
                          { value: "enhanced" as RetrievalMode,       label: t("chat_retrieval_enhanced"), desc: t("chat_retrieval_enhanced_desc") },
                          { value: "graph_only" as RetrievalMode,     label: t("chat_retrieval_graph"),    desc: t("chat_retrieval_graph_desc") },
                          { value: "graph_mixed" as RetrievalMode, label: t("chat_retrieval_graph_mixed"), desc: t("chat_retrieval_graph_mixed_desc") },
                          { value: "deep_thinking" as RetrievalMode,  label: t("chat_retrieval_deep"),     desc: t("chat_retrieval_deep_desc") },
                          { value: "fulltext" as RetrievalMode,       label: t("chat_retrieval_fulltext"), desc: t("chat_retrieval_fulltext_desc") },
                        ] as { value: RetrievalMode; label: string; desc: string }[]
                      ).map(({ value, label, desc }) => {
                        // 能不能选照能力表：表还没取到时除默认档位外先置灰。
                        const disabled = value !== DEFAULT_MODE && (!askModes[value] || modeBlocked(value, graphConfirmedReady));
                        const hint = askModes[value]?.uses_graph ? graphHint : undefined;
                        const selected = retrievalMode === value;
                        return (
                          <button
                            key={value}
                            type="button"
                            title={hint}
                            onClick={() => { if (!disabled) setRetrievalMode(value); }}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 10,
                              width: "100%",
                              padding: "7px 8px",
                              borderRadius: "var(--radius-md)",
                              background: selected ? "var(--accent-soft)" : "transparent",
                              border: "none",
                              cursor: disabled ? "not-allowed" : "pointer",
                              textAlign: "left",
                              opacity: disabled ? 0.38 : 1,
                            }}
                          >
                            <span
                              style={{
                                width: 12,
                                height: 12,
                                borderRadius: "50%",
                                flexShrink: 0,
                                border: `2px solid ${selected ? "var(--accent)" : "var(--fg-subtle)"}`,
                                background: selected ? "var(--accent)" : "transparent",
                                display: "flex",
                                alignItems: "center",
                                justifyContent: "center",
                              }}
                            >
                              {selected && (
                                <span
                                  style={{
                                    width: 4,
                                    height: 4,
                                    borderRadius: "50%",
                                    background: "white",
                                    display: "block",
                                  }}
                                />
                              )}
                            </span>
                            <span style={{ display: "flex", flexDirection: "column", gap: 1 }}>
                              <span
                                style={{
                                  fontSize: 12,
                                  fontWeight: 600,
                                  color: selected ? "var(--accent)" : "var(--fg)",
                                  lineHeight: 1.2,
                                }}
                              >
                                {label}
                              </span>
                              <span style={{ fontSize: 10, color: "var(--fg-muted)", lineHeight: 1.3 }}>
                                {desc}
                              </span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                    <ToggleRow label={t("chat_use_english_retrieval")} on={useEnglishRetrieval} onToggle={toggleEnglishRetrieval} />
                    <ToggleRow
                      label={t("chat_use_context")}
                      hint={t("chat_use_context_hint")}
                      on={useContext}
                      onToggle={toggleUseContext}
                    />
                    {useContext && (
                      <ToggleRow label={t("chat_show_rewrite")} on={showRewrite} onToggle={toggleShowRewrite} />
                    )}
                    <ToggleRow
                      label={t("chat_model_thinking")}
                      hint={t("chat_model_thinking_hint")}
                      on={modelThinking}
                      onToggle={toggleModelThinking}
                    />
                    {/* Answer language */}
                    <div
                      style={{ padding: "6px 8px 4px", borderTop: "1px solid var(--border)" }}
                    >
                      <div
                        style={{
                          fontSize: 10,
                          fontWeight: 700,
                          color: "var(--fg-subtle)",
                          marginBottom: 5,
                          letterSpacing: ".05em",
                          textTransform: "uppercase",
                        }}
                      >
                        {t("chat_answer_language")}
                      </div>
                      <div style={{ display: "flex", gap: 4 }}>
                        {(["auto", "zh", "en"] as const).map((l) => (
                          <button
                            key={l}
                            type="button"
                            onClick={() => setAnswerLanguage(l)}
                            style={{
                              flex: 1,
                              padding: "4px 0",
                              fontSize: 11,
                              borderRadius: 6,
                              cursor: "pointer",
                              border: "1px solid var(--border)",
                              background: answerLanguage === l ? "var(--accent-soft)" : "var(--bg-inset)",
                              color: answerLanguage === l ? "var(--accent)" : "var(--fg-subtle)",
                              fontWeight: answerLanguage === l ? 600 : 400,
                              transition: "all .12s",
                            }}
                          >
                            {{ auto: t("chat_lang_auto"), zh: t("chat_lang_zh"), en: t("chat_lang_en") }[l]}
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                </Popover>
              </div>

              {/* 全文 / 只用图谱不联网补充（后端 EXTERNAL_SKIPPED_MODES）：开关变暗并说明；仍可切换，切回其他检索方式后生效。 */}
              <Tooltip
                label={externalSkipped ? t("chat_external_skipped_hint") : externalOn ? t("chat_external_on_hint") : t("chat_external_off_hint")}
                side="top"
              >
                <button
                  type="button"
                  aria-pressed={externalOn}
                  className={`chat-external-toggle ${externalOn ? "on" : ""} ${externalSkipped ? "is-skipped" : ""}`}
                  onClick={() => setExternalFor(externalOn ? null : (conversationId ?? "pending"))}
                >
                  <Icon name="globe" size={12} /> {t("chat_external_toggle")}
                </button>
              </Tooltip>

              <span style={{ flex: 1 }} />

              {/* Send */}
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={!input.trim() || loading}
                loading={loading}
                style={{ height: 28 }}
              >
                <Icon name="send" size={13} /> {t("ask_send")}
              </Button>
            </div>
          </div>
        </form>
      </div>
    </section>
  );
}
