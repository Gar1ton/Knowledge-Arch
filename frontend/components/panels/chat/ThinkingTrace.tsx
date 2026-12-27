"use client";
import React, { useState } from "react";
import { Badge } from "@/components/ds/Badge";
import { Icon } from "@/components/ds/Icon";
import type { I18nKey } from "@/lib/i18n";
import type { AskSource, LiveProgressDetail, ThinkingTrace } from "@/lib/api";
import { SourceMini } from "./SourceMini";

export function ScopeDocOption({ label, title, selected, onClick }: {
  label: string;
  title: string;
  selected: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      role="option"
      aria-selected={selected}
      onClick={onClick}
      title={title}
      style={{
        display: "flex",
        alignItems: "center",
        gap: 6,
        width: "100%",
        padding: "6px 8px",
        borderRadius: "var(--radius-md)",
        background: selected ? "var(--accent-soft)" : "transparent",
        border: "none",
        cursor: "pointer",
        textAlign: "left",
        fontSize: 12,
        color: "var(--fg)",
      }}
    >
      <Icon name="file" size={11} />
      <span style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
        <span style={{ fontSize: 10, color: "var(--fg-subtle)" }}>{label}</span>
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{title}</span>
      </span>
    </button>
  );
}

// 思考过程：默认收起、可点击展开的可折叠区块（与 sources 一致的轻量样式）。
/** 答案下方的引用来源：与思考过程一样可折叠，默认收起（正文里点 [n] 仍可直接打开）。 */
export function SourcesSection({
  sources,
  onCite,
  t,
}: {
  sources: AskSource[];
  onCite: (n: number) => void;
  t: (key: I18nKey, vars?: Record<string, string | number>) => string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="ans-row">
      <button type="button" className="ans-row-head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span className="ans-row-icon"><Icon name="quote" size={13} /></span>
        <span className="ans-row-label"><span>{t("chat_sources_title", { n: sources.length })}</span></span>
        <span className="ans-row-end"><span className={`ans-row-chev ${open ? "is-open" : ""}`}>▸</span></span>
      </button>
      {open && (
        <div className="ans-row-body">
          <div className="ans-row-hint">{t("chat_sources_open")}</div>
          {sources.map((s) => (
            <SourceMini key={s.n} s={s} onClick={() => onCite(s.n)} />
          ))}
        </div>
      )}
    </div>
  );
}

export function ThinkingTraceView({
  trace,
  t,
}: {
  trace: ThinkingTrace;
  t: (key: I18nKey, vars?: Record<string, string | number>) => string;
}) {
  const [open, setOpen] = useState(false);
  const statusLabel = trace.degraded
    ? t("chat_thinking_degraded")
    : trace.verified
      ? t("chat_thinking_verified")
      : t("chat_thinking_unverified");
  return (
    <div className="ans-row">
      <button type="button" className="ans-row-head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span className="ans-row-icon"><Icon name="sparkle" size={13} /></span>
        <span className="ans-row-label">
          <span>{t("chat_thinking_title")}</span>
          <span>
            <Badge tone={trace.degraded ? "warn" : trace.verified ? "ok" : "neutral"}>{statusLabel}</Badge>
          </span>
          {!trace.verified && trace.verify_missing.length > 0 && (
            <span className="ans-row-warn">{t("chat_thinking_gap_count", { n: trace.verify_missing.length })}</span>
          )}
        </span>
        <span className="ans-row-end"><span className={`ans-row-chev ${open ? "is-open" : ""}`}>▸</span></span>
      </button>
      {trace.degraded && trace.degraded_reason && (
        <div
          style={{
            fontSize: 10,
            color: "var(--warn)",
            marginTop: 3,
            marginLeft: 2,
            lineHeight: 1.5,
            wordBreak: "break-all",
          }}
        >
          {trace.degraded_reason}
        </div>
      )}
      {open && (
        <div style={{ marginTop: 7, fontSize: 11, lineHeight: 1.65, color: "var(--fg-muted)", overflowWrap: "anywhere" }}>
          {trace.checklist.length > 0 && (
            <div style={{ marginBottom: 7 }}>
              <div style={{ fontWeight: 600, color: "var(--fg-subtle)", marginBottom: 2 }}>
                {t("chat_thinking_checklist")}
              </div>
              {trace.checklist.map((item) => (
                <div key={item.id} style={{ display: "flex", gap: 6, alignItems: "baseline" }}>
                  <span style={{ color: item.satisfied ? "var(--ok)" : "var(--fg-subtle)" }}>
                    {item.satisfied ? "✓" : "○"}
                  </span>
                  <span style={{ color: "var(--fg)" }}>
                    {item.text}
                    {item.critical && <span style={{ color: "var(--warn)", marginLeft: 4 }}>*</span>}
                  </span>
                </div>
              ))}
            </div>
          )}
          {trace.rounds.map((r) => (
            <div key={r.round} style={{ marginBottom: 5 }}>
              <div style={{ fontWeight: 600, color: "var(--fg-subtle)" }}>
                {t("chat_thinking_round", { n: r.round })}
              </div>
              {r.queries.length > 0 && (
                <div>
                  {t("chat_thinking_queries")}: {r.queries.join(" · ")}
                </div>
              )}
              {r.gaps.length > 0 && (
                <div>
                  {t("chat_thinking_gaps")}: {r.gaps.join(" · ")}
                </div>
              )}
              {r.discovered && r.discovered.length > 0 && (
                <div style={{ color: "var(--ok)" }}>
                  ✦ {t("chat_thinking_discovered")}: {r.discovered.join(" · ")}
                </div>
              )}
            </div>
          ))}
          {trace.verify_missing.length > 0 && (
            <div style={{ color: "var(--warn)", marginBottom: 4 }}>
              {t("chat_thinking_missing")}: {trace.verify_missing.join(" · ")}
            </div>
          )}
          {trace.verify_notes && trace.verify_notes.length > 0 && (
            <div style={{ color: "var(--fg-muted)", marginBottom: 4 }}>
              {t("chat_thinking_notes")}: {trace.verify_notes.join(" · ")}
            </div>
          )}
          <div style={{ color: "var(--fg-subtle)" }}>
            {t("chat_thinking_tokens", { n: trace.est_total_tokens })}
          </div>
        </div>
      )}
    </div>
  );
}

// 深度思考进行中的实时推演视图：随轮询逐轮出现，复用与最终 ThinkingTraceView 一致的行布局。
export function LiveThinkingView({
  detail,
  t,
}: {
  detail: LiveProgressDetail;
  t: (key: I18nKey, vars?: Record<string, string | number>) => string;
}) {
  return (
    <div style={{ fontSize: 11, lineHeight: 1.65, color: "var(--fg-muted)", flex: 1, minWidth: 0, overflowWrap: "anywhere" }}>
      {detail.checklist.length > 0 && (
        <div style={{ marginBottom: 6 }}>
          <div style={{ fontWeight: 600, color: "var(--fg-subtle)", marginBottom: 2 }}>
            {t("chat_thinking_checklist")}
          </div>
          {detail.checklist.map((item) => (
            <div key={item.id} style={{ display: "flex", gap: 6, alignItems: "baseline" }}>
              <span style={{ color: item.satisfied ? "var(--ok)" : "var(--fg-subtle)" }}>
                {item.satisfied ? "✓" : "○"}
              </span>
              <span style={{ color: "var(--fg)" }}>
                {item.text}
                {item.critical && <span style={{ color: "var(--warn)", marginLeft: 4 }}>*</span>}
              </span>
            </div>
          ))}
        </div>
      )}
      {detail.rounds.map((r) => (
        <div key={r.round} style={{ marginBottom: 5 }}>
          <div style={{ fontWeight: 600, color: "var(--fg-subtle)" }}>
            {t("chat_thinking_round", { n: r.round })}
          </div>
          {r.queries.length > 0 && (
            <div>
              {t("chat_thinking_queries")}: {r.queries.join(" · ")}
            </div>
          )}
          {r.gaps.length > 0 && (
            <div>
              {t("chat_thinking_gaps")}: {r.gaps.join(" · ")}
            </div>
          )}
          {r.discovered && r.discovered.length > 0 && (
            <div style={{ color: "var(--ok)" }}>
              ✦ {t("chat_thinking_discovered")}: {r.discovered.join(" · ")}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

