"use client";
import React from "react";
import { createPortal } from "react-dom";
import { Button } from "@/components/ds/Button";
import { Z } from "@/lib/zLayers";
import { useI18n } from "@/lib/i18n";
import { formatDuration, type GraphBuildDialogState } from "./types";

// ─── GraphBuildDialog ─────────────────────────────────────────

export function GraphBuildDialog({
  state,
  onBuild,
  onFallback,
  onCancel,
}: {
  state: GraphBuildDialogState;
  onBuild: () => void;
  onFallback: () => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const rows: [string, string][] = state.estimate
    ? [
        [t("chat_est_collection"), state.estimate.collection],
        [t("chat_est_docs"), String(state.estimate.docs_count)],
        [t("chat_est_chunks"), String(state.estimate.chunks_count)],
        [t("chat_est_llm_calls"), `${state.estimate.estimated_llm_calls_min} – ${state.estimate.estimated_llm_calls_max}`],
        [
          t("chat_est_duration"),
          `${formatDuration(state.estimate.estimated_duration_seconds_min)} – ${formatDuration(state.estimate.estimated_duration_seconds_max)}`,
        ],
      ]
    : [[t("chat_est_collection"), state.collection]];

  if (typeof document === "undefined") return null;

  return createPortal(
    <div
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0,0,0,.35)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: Z.dialog,
      }}
      onClick={(e) => e.target === e.currentTarget && !state.building && onCancel()}
    >
      <div
        style={{
          background: "var(--surface)",
          border: "1px solid var(--border)",
          borderRadius: "var(--radius-3xl)",
          padding: 24,
          width: 410,
          boxShadow: "var(--shadow-pop)",
          display: "flex",
          flexDirection: "column",
          gap: 16,
        }}
      >
        <div>
          <h3 style={{ margin: "0 0 5px", fontSize: 15, fontWeight: 700, color: "var(--heading)" }}>
            {t("chat_graph_mixed_title")}
          </h3>
          <p style={{ margin: 0, fontSize: 11, lineHeight: 1.6, color: "var(--fg-muted)" }}>
            {state.reason}
          </p>
        </div>
        <div
          style={{
            background: "var(--bg-inset)",
            border: "1px solid var(--border)",
            borderRadius: 10,
            overflow: "hidden",
          }}
        >
          {rows.map(([label, value], i) => (
            <div
              key={label}
              style={{
                display: "flex",
                justifyContent: "space-between",
                gap: 12,
                padding: "8px 14px",
                borderTop: i > 0 ? "1px solid var(--border)" : undefined,
              }}
            >
              <span style={{ fontSize: 12, color: "var(--fg-muted)" }}>{label}</span>
              <span style={{ fontSize: 12, fontFamily: "var(--font-mono)", color: "var(--fg)", fontWeight: 600 }}>
                {value}
              </span>
            </div>
          ))}
        </div>
        {state.estimate?.estimate_notice && (
          <div
            style={{
              fontSize: 11,
              lineHeight: 1.6,
              color: "var(--warn)",
              background: "color-mix(in srgb, var(--warn) 10%, transparent)",
              border: "1px solid color-mix(in srgb, var(--warn) 30%, transparent)",
              borderRadius: 8,
              padding: "8px 12px",
            }}
          >
            {state.estimate.estimate_notice}
          </div>
        )}
        <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", flexWrap: "wrap" }}>
          <Button variant="ghost" size="sm" disabled={state.building} onClick={onCancel}>
            {t("btn_cancel")}
          </Button>
          <Button variant="outline" size="sm" disabled={state.building} onClick={onFallback}>
            {t("chat_use_milvus_once")}
          </Button>
          {state.canBuild && state.estimate && (
            <Button size="sm" loading={state.building} onClick={onBuild}>
              {t("chat_start_build")}
            </Button>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}

