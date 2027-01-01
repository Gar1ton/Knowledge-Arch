"use client";
import React from "react";
import { Button } from "@/components/ds/Button";
import { useI18n } from "@/lib/i18n";
import { FactsDialog } from "./FactsDialog";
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

  return (
    <FactsDialog title={t("chat_graph_mixed_title")} body={state.reason} rows={rows}
      warning={state.estimate?.estimate_notice} busy={state.building} onCancel={onCancel}>
      <Button variant="outline" size="sm" disabled={state.building} onClick={onFallback}>
        {t("chat_use_milvus_once")}
      </Button>
      {state.canBuild && state.estimate && (
        <Button size="sm" loading={state.building} onClick={onBuild}>{t("chat_start_build")}</Button>
      )}
    </FactsDialog>
  );
}
