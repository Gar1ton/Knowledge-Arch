"use client";
import React, { useState } from "react";
import { Badge } from "@/components/ds/Badge";
import { Icon } from "@/components/ds/Icon";
import { Tooltip } from "@/components/ds/Tooltip";
import { useI18n } from "@/lib/i18n";
import { AnswerMarkdown } from "@/components/panels/AnswerMarkdown";
import { SourcesSection, ThinkingTraceView } from "./ThinkingTrace";
import { externalReason, retrievalModeLabel, scopeLabel, type Message } from "./types";

// ─── MessageBubble ────────────────────────────────────────────

const ACTION_BTN: React.CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  gap: 4,
  fontSize: 11,
  fontWeight: 500,
  color: "var(--fg-muted)",
  background: "transparent",
  border: "1px solid var(--border)",
  borderRadius: "var(--radius-pill)",
  padding: "3px 9px",
  cursor: "pointer",
  fontFamily: "var(--font-sans)",
};

export function MessageBubble({
  msg,
  onCite,
  onPin,
  onSaveNote,
  onPushNotion,
  notionEnabled,
  showRewrite,
  onOpenSources,
}: {
  msg: Message;
  onOpenSources?: (captureId: string) => void;
  onCite: (n: number) => void;
  onPin: () => void;
  onSaveNote: () => void;
  onPushNotion?: () => void;
  notionEnabled?: boolean;
  showRewrite?: boolean;
}) {
  const [hover, setHover] = useState(false);
  const { t } = useI18n();
  const isUser = msg.role === "user";

  if (isUser) {
    return (
      <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 14 }}>
        <div
          style={{
            maxWidth: "86%",
            background: "var(--accent-soft)",
            color: "var(--fg)",
            borderRadius: "10px 10px 3px 10px",
            padding: "9px 12px",
            fontSize: 12.5,
            lineHeight: 1.6,
            overflowWrap: "anywhere",
          }}
        >
          {msg.content}
        </div>
      </div>
    );
  }

  return (
    <div
      style={{ marginBottom: 16 }}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
    >
      <div
        style={{
          maxWidth: "94%",
          background: "var(--surface)",
          border: `1px solid ${msg.pinned ? "var(--border-strong)" : "var(--border)"}`,
          borderRadius: "10px 10px 10px 3px",
          padding: "10px 13px",
          boxShadow: "var(--shadow-card)",
        }}
      >
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6, marginBottom: 7 }}>
          <Badge tone="neutral">{retrievalModeLabel(msg.actualRetrievalMode, t)}</Badge>
          {msg.scope && (
            <Badge tone="neutral">
              <Icon name={msg.scope.doc_id ? "file" : "folder"} size={9} />{" "}
              <span
                title={t("chat_scope_answered", { scope: scopeLabel(msg.scope, t) })}
                style={{
                  maxWidth: 160,
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  display: "inline-block",
                  verticalAlign: "bottom",
                }}
              >
                {scopeLabel(msg.scope, t)}
              </span>
            </Badge>
          )}
          {msg.pinned && (
            <Badge>
              <Icon name="pin" size={9} /> {t("chat_locked")}
            </Badge>
          )}
        </div>
        {/* v1.1.0：校验告警前置到正文之前——读完整篇才发现「未通过证据校验」为时已晚。
            与存库回放（stored_answer）同序。 */}
        {msg.answerNotice && (
          <div
            style={{
              marginBottom: 8,
              paddingBottom: 8,
              borderBottom: "1px solid var(--border)",
              fontSize: 11,
              lineHeight: 1.6,
              color: "var(--warn)",
              overflowWrap: "anywhere",
            }}
          >
            ⚠️ {msg.answerNotice.replace(/\*\*/g, "")}
          </div>
        )}
        <AnswerMarkdown text={msg.content} sources={msg.sources} onCite={onCite} />
        {showRewrite && msg.standaloneQuestion && (
          <div style={{ marginTop: 8, fontSize: 11, lineHeight: 1.5, color: "var(--fg-subtle)", overflowWrap: "anywhere" }}>
            {t("chat_understood_as", { question: msg.standaloneQuestion })}
          </div>
        )}
        {msg.external && msg.external.status === "ok" && msg.external.capture_id && (
          <div className="ans-row">
            <div className="ans-row-head">
              <span className="ans-row-icon"><Icon name="globe" size={13} /></span>
              {/* 两段各自不断开：放不下时第二段整段换行，不会把「工具调用」从中间断开。 */}
              <span className="ans-row-label">
                <span>{t("chat_external_bar", { used: msg.external.used ?? 0, cited: msg.external.cited ?? 0 })}</span>
                <span className="ans-row-sub">{msg.external.full_text == null
                  ? t("chat_external_bar_calls", { calls: msg.external.calls ?? 0 })
                  : t("chat_external_bar_read", { n: msg.external.full_text })}</span>
              </span>
              {/* 进入来源栏是这条回答的主要后续操作：做成实心按钮，不用文字链接。 */}
              <span className="ans-row-end">
                <button type="button" className="chat-external-open"
                  onClick={() => onOpenSources?.(msg.external!.capture_id!)}>
                  {t("chat_external_view")}
                  <Icon name="chevR" size={12} />
                </button>
              </span>
            </div>
          </div>
        )}
        {msg.external && msg.external.status !== "ok" && (
          <div className="ans-row is-warn">
            <div className="ans-row-head">
              <span className="ans-row-icon"><Icon name="globe" size={13} /></span>
              <span className="ans-row-label">
                <span className="ans-row-wrap">{t("chat_external_unavailable", { reason: externalReason(msg.external, t) })}</span>
              </span>
            </div>
          </div>
        )}
        {msg.sources && msg.sources.length > 0 && (
          <SourcesSection sources={msg.sources} onCite={onCite} t={t} />
        )}
        {msg.thinkingTrace && <ThinkingTraceView trace={msg.thinkingTrace} t={t} />}
      </div>
      <div
        style={{
          display: "flex",
          gap: 4,
          marginTop: 6,
          opacity: hover || msg.pinned ? 1 : 0.4,
          transition: "opacity .15s",
        }}
      >
        <Tooltip label={t("chat_add_linked_note_tip")} side="top">
          <button onClick={onSaveNote} style={ACTION_BTN}>
            <Icon name="link" size={12} /> {t("chat_add_linked_note")}
          </button>
        </Tooltip>
        <Tooltip label={msg.pinned ? t("chat_unlock_answer") : t("chat_lock_answer")} side="top">
          <button
            onClick={onPin}
            style={{ ...ACTION_BTN, color: msg.pinned ? "var(--accent)" : "var(--fg-muted)" }}
          >
            <Icon name="pin" size={12} /> {msg.pinned ? t("chat_answer_locked") : t("chat_lock_answer_short")}
          </button>
        </Tooltip>
        {notionEnabled && onPushNotion && (
          <Tooltip label={t("chat_push_notion_tip")} side="top">
            <button onClick={onPushNotion} style={ACTION_BTN}>
              <Icon name="layers" size={12} /> {t("chat_push_notion")}
            </button>
          </Tooltip>
        )}
      </div>
    </div>
  );
}

