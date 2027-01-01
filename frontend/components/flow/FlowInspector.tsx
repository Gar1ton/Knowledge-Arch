"use client";
/**
 * 数据流页右侧的详细栏：一个节点的全部设置与操作（开关、设置项、缺依赖、重建索引、专属操作）。
 * 打开过的节点保持挂载，切到别的节点时没保存的改动不会丢；保存按钮在底部，是唯一的保存入口。
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import type { DependencyStatus, PipelineStage } from "@/lib/api";
import type { FlowConfigSnapshot, QuickConfigDirty, QuickConfigHandle, QuickConfigUpdate } from "./QuickConfigPanel";
import type { Provider, ProviderPreset, SettingItem } from "@/lib/settingsApi";
import type { I18nKey, Lang, TFunc } from "@/lib/i18n";
import {
  backendLabel,
  buildDetailParts,
  FIELD_LABEL_KEYS,
  hiddenSettingKeys,
  isFlowStageId,
  NODE_LABEL_KEYS,
  STAGE_META,
  SWITCH_MAP,
  type FlowStageId,
  type FlowStageStatus,
} from "./model";
import { AlertIcon, ArrowIcon, LockIcon, XIcon } from "./Icons";
import { RIVERS } from "./flowLayout";
import { QuickConfigPanel } from "./QuickConfigPanel";

const STATUS_CLASS: Record<FlowStageStatus, string> = {
  ready: "is-ready",
  degraded: "is-degraded",
  off: "is-off-status",
  info: "is-info",
};

const STATUS_KEY: Record<FlowStageStatus, I18nKey> = {
  ready: "flow_status_ready",
  degraded: "flow_status_degraded",
  off: "flow_status_off",
  info: "flow_status_info",
};

function Field({ label, locked, children }: React.PropsWithChildren<{ label: string; locked?: boolean }>) {
  return (
    <div className="flow-field">
      <div className="flow-field-label">
        {label}
        {locked && <span className="flow-field-lock"><LockIcon /></span>}
      </div>
      {children}
    </div>
  );
}

function Segmented({
  options,
  value,
  lang,
  disabled,
  status,
  justActivatedValue,
  lockedOptions,
  lockedTitle,
  onChange,
}: {
  options: string[];
  value: string;
  lang: Lang;
  disabled: boolean;
  status: FlowStageStatus;
  justActivatedValue: string | null;
  lockedOptions?: Set<string>;
  lockedTitle?: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="flow-segmented" role="group">
      {options.map((option) => {
        const active = option === value;
        const locked = lockedOptions?.has(option) ?? false;
        return (
          <button
            key={option}
            type="button"
            className={`flow-segmented-option ${active ? "is-active" : ""} ${locked ? "is-locked" : ""} ${active && justActivatedValue === option ? "seg-flash" : ""} ${STATUS_CLASS[status]}`}
            disabled={disabled || active || locked}
            title={locked ? lockedTitle : undefined}
            onClick={(event) => {
              event.stopPropagation();
              if (!active && !locked) onChange(option);
            }}
          >
            {locked && <span className="flow-seg-lock"><LockIcon /></span>}
            {backendLabel(option, lang)}
          </button>
        );
      })}
    </div>
  );
}

function ReadonlyField({ value, lang }: { value: string; lang: Lang }) {
  return <div className="flow-readonly-field">{backendLabel(value, lang)}</div>;
}

function DepRow({
  dep,
  installing,
  t,
  onInstall,
}: {
  dep: DependencyStatus;
  installing: string | null;
  t: TFunc;
  onInstall: (dep: DependencyStatus) => void;
}) {
  const depName = t(`flow_dep_${dep.key}` as I18nKey);
  const isInstalling = installing === dep.key;
  // 顶层包在、运行时不可用（如缺 milvus-lite）：标题说清是「运行时不可用」，
  // 副行给后端下发的具体修复建议，而不是重复一条装了也没用的 pip 规格。
  const runtimeBroken = dep.installed && dep.runtime_ready === false;
  const hint = dep.runtime_hint ?? "";
  return (
    <div className="flow-dep-row" onClick={(event) => event.stopPropagation()}>
      <span className="flow-dep-icon"><AlertIcon /></span>
      <div className="flow-dep-text">
        <span className="flow-dep-name">
          {runtimeBroken
            ? `${t("flow_dep_runtime_broken")}: ${depName}`
            : `${t(dep.required ? "flow_missing_required_dep" : "flow_missing_dep")}: ${depName}`}
        </span>
        <code className="flow-dep-pip">{hint || dep.pip_spec}</code>
      </div>
      <button
        type="button"
        className="flow-dep-button"
        disabled={isInstalling}
        onClick={(event) => {
          event.stopPropagation();
          onInstall(dep);
        }}
      >
        {isInstalling ? t("flow_deps_installing") : t("flow_install_now")}
      </button>
    </div>
  );
}

export type FlowInspectorProps = {
  stage: PipelineStage;
  dependencies: DependencyStatus[];
  lang: Lang;
  t: TFunc;
  saving: boolean;
  installing: string | null;
  justActivatedValue: string | null;
  rebuildingIndex: boolean;
  restartPending: boolean;
  /** 当前显示的那个；其余打开过的只保留草稿，不显示。 */
  active: boolean;
  config: FlowConfigSnapshot;
  settingsItems: SettingItem[];
  providers: Provider[];
  presets: ProviderPreset[];
  onNotify: (message: string, kind: "ok" | "error" | "info") => void;
  onEditingChange?: (stageId: string, editing: boolean) => void;
  onSelect: (id: FlowStageId) => void;
  onDismiss: () => void;
  onSwitch: (stage: PipelineStage, value: string) => void;
  onQuickConfigSave: (stageId: FlowStageId, updates: QuickConfigUpdate[]) => void;
  onRefresh?: () => Promise<void>;
  onInstall: (dep: DependencyStatus) => void;
  onRebuildIndex: () => void;
  onRestartService?: () => void;
  restarting?: boolean;
  onClearMilvusLock?: () => void;
  clearingMilvusLock?: boolean;
  onClose?: () => void;
};

export function FlowInspector({
  stage,
  dependencies,
  lang,
  t,
  saving,
  installing,
  justActivatedValue,
  rebuildingIndex,
  restartPending,
  active,
  onEditingChange,
  onSelect,
  onDismiss,
  config,
  settingsItems,
  providers,
  presets,
  onNotify,
  onSwitch,
  onQuickConfigSave,
  onRefresh,
  onInstall,
  onRebuildIndex,
  onRestartService,
  restarting,
  onClearMilvusLock,
  clearingMilvusLock,
  onClose,
}: FlowInspectorProps) {
  // 底部按钮是唯一保存入口：草稿态由 QuickConfigPanel 经 onDirtyChange 上报，save 经 ref 触发。
  const panelRef = useRef<QuickConfigHandle>(null);
  const [dirty, setDirty] = useState<QuickConfigDirty>({ count: 0, canSave: false });
  const [advancedOpen, setAdvancedOpen] = useState(false);
  // 高级折叠通过 Portal 渲到内容最底部的槽位。
  const [advancedSlot, setAdvancedSlot] = useState<HTMLElement | null>(null);
  const handleDirtyChange = useCallback((state: QuickConfigDirty) => {
    setDirty((prev) => (prev.count === state.count && prev.canSave === state.canSave ? prev : state));
  }, []);
  const handleToggleAdvanced = useCallback(() => setAdvancedOpen((v) => !v), []);
  const isDirty = dirty.count > 0;
  const showRestartPending = !isDirty && restartPending;
  const stageId = stage.id;

  // 向上报告本节点是否处于编辑（dirty）态，供页面暂停自动刷新；卸载时报告 false。
  useEffect(() => {
    onEditingChange?.(stageId, isDirty);
  }, [isDirty, stageId, onEditingChange]);
  useEffect(() => () => onEditingChange?.(stageId, false), [stageId, onEditingChange]);

  if (!isFlowStageId(stage.id)) return null;

  const id = stage.id as FlowStageId;
  const meta = STAGE_META[id];
  const canSwitch = Boolean(SWITCH_MAP[id]) && stage.candidates.length > 1;
  const neighbours = RIVERS.filter((r) => r.from === id || r.to === id).map((r) => (r.from === id ? r.to : r.from));
  const detailParts = buildDetailParts(stage, lang, t("flow_engines"));
  const missingDeps = stage.required_deps
    .map((key) => dependencies.find((dep) => dep.key === key))
    // runtime_ready=false 与「没装」同等对待：pymilvus 装了但缺 milvus-lite 时，
    // 节点必须显示未就绪并给出修复入口，而不是因为顶层包在就显示绿灯。
    .filter((dep): dep is DependencyStatus =>
      Boolean(dep && (!dep.installed || dep.runtime_ready === false)),
    );
  const fieldKey = FIELD_LABEL_KEYS[id] ?? "flow_current";
  // 还在等 Embedding 时没有可重建的东西，只显示等待提示。
  const needsMilvusRebuild =
    id === "vector_store" &&
    stage.current === "milvus" &&
    stage.detail.waiting_for_embedding !== true &&
    (stage.detail.rebuild_required === true ||
      Number(stage.detail.pending_reindex_count ?? 0) > 0);
  const milvusReason =
    typeof stage.detail.reason === "string" && stage.detail.reason
      ? stage.detail.reason
      : "";
  const milvusLockDetected = id === "vector_store" && stage.detail.lock_detected === true;
  const embeddingProbeStatus =
    id === "embedding" && typeof stage.detail.probe_status === "string"
      ? stage.detail.probe_status
      : "";
  const embeddingReason =
    id === "embedding" && typeof stage.detail.reason === "string" ? stage.detail.reason.trim() : "";
  const showEmbeddingAlert =
    id === "embedding" &&
    stage.status === "degraded" &&
    (embeddingProbeStatus === "timeout" ||
      embeddingProbeStatus === "failed" ||
      embeddingProbeStatus === "background_ready");
  const embeddingAlertTitle =
    embeddingProbeStatus === "timeout"
      ? t("flow_embedding_timeout_title")
      : embeddingProbeStatus === "background_ready"
        ? t("flow_embedding_bg_ready_title")
        : t("flow_embedding_failed_title");
  const vectorWaitingError =
    id === "vector_store" &&
    stage.detail.waiting_for_embedding === true &&
    (stage.detail.embedding_probe_status === "timeout" ||
      stage.detail.embedding_probe_status === "failed" ||
      stage.detail.embedding_probe_status === "background_ready");

  return (
    <section
      data-tour={active ? `node-${stage.id}` : undefined}
      aria-label={t(meta.titleKey)}
      className={`flow-inspector ${STATUS_CLASS[stage.status]} ${isDirty ? "is-dirty" : ""} ${showRestartPending ? "is-restart-pending" : ""}`}
      hidden={!active}
    >
      <header className="flow-inspector-head">
        <h2>{t(meta.titleKey)}</h2>
        <span className="flow-inspector-status">
          {showRestartPending ? t("flow_status_pending_restart") : t(STATUS_KEY[stage.status])}
        </span>
        <button type="button" className="flow-inspector-close" aria-label={t("flow_inspector_close")} onClick={onDismiss}>
          <XIcon />
        </button>
      </header>

      <div className="flow-inspector-scroll">
        <p className="flow-node-desc">{t(meta.descKey)}</p>

        <div className="flow-node-body">
          {/* v0.28.0：Ask 不再有可切换 mode（仅 inject），不渲染字段，仅保留 rerank 信息条。 */}
          {id !== "ask" && (canSwitch ? (
            <Field label={t(fieldKey)}>
              <Segmented
                options={stage.candidates}
                value={stage.current}
                lang={lang}
                disabled={saving}
                status={stage.status}
                justActivatedValue={justActivatedValue}
                onChange={(value) => onSwitch(stage, value)}
              />
            </Field>
          ) : (
            <Field label={t(fieldKey)} locked>
              <ReadonlyField value={stage.current} lang={lang} />
            </Field>
          ))}

          {detailParts.length > 0 && (
            <div className="flow-meta-strip">
              {detailParts.map((part) => <span key={part} className="flow-meta-chip">{part}</span>)}
            </div>
          )}

          {showEmbeddingAlert && (
            <div className="flow-dep-row flow-dep-row--detail" onClick={(event) => event.stopPropagation()}>
              <div className="flow-dep-head">
                <span className="flow-dep-icon"><AlertIcon /></span>
                <span className="flow-dep-name">{embeddingAlertTitle}</span>
                {onRestartService && (
                  <button
                    type="button"
                    className="flow-dep-button"
                    disabled={restarting}
                    onClick={(event) => {
                      event.stopPropagation();
                      onRestartService();
                    }}
                  >
                    {restarting
                      ? t("flow_restart_running")
                      : embeddingProbeStatus === "background_ready"
                        ? t("flow_restart_service")
                        : t("flow_embedding_retry")}
                  </button>
                )}
              </div>
              {embeddingReason && <p className="flow-dep-reason">{embeddingReason}</p>}
            </div>
          )}

          {id === "vector_store" && stage.detail.waiting_for_embedding === true && (
            <div className={`flow-consequence ${vectorWaitingError ? "flow-consequence--warn" : ""}`}>
              {vectorWaitingError
                ? t("flow_vector_waiting_embedding_error")
                : t("flow_vector_waiting_embedding")}
            </div>
          )}

          {canSwitch && stage.consequence !== "none" && (
            <div className={`flow-consequence ${stage.consequence === "rebuild" ? "flow-consequence--warn" : ""}`}>
              {stage.consequence === "rebuild" ? t("flow_consequence_rebuild") : t("flow_consequence_restart")}
            </div>
          )}

          <QuickConfigPanel
            ref={panelRef}
            stage={stage}
            config={config}
            settingsItems={settingsItems}
            providers={providers}
            presets={presets}
            hiddenKeys={hiddenSettingKeys(id)}
            onNotify={onNotify}
            lang={lang}
            t={t}
            saving={saving}
            onSave={onQuickConfigSave}
            onRefresh={onRefresh}
            onDirtyChange={handleDirtyChange}
            advancedOpen={advancedOpen}
            onToggleAdvanced={handleToggleAdvanced}
            advancedSlot={advancedSlot}
          />

          {missingDeps.map((dep) => (
            <DepRow key={dep.key} dep={dep} installing={installing} t={t} onInstall={onInstall} />
          ))}

          {needsMilvusRebuild && (
            <div className="flow-dep-row" onClick={(event) => event.stopPropagation()}>
              <span className="flow-dep-icon"><AlertIcon /></span>
              <div className="flow-dep-text">
                <span className="flow-dep-name">{t("flow_milvus_rebuild_required")}</span>
                {milvusReason && <code className="flow-dep-pip">{milvusReason}</code>}
              </div>
              <button
                type="button"
                className="flow-dep-button"
                disabled={rebuildingIndex}
                onClick={(event) => {
                  event.stopPropagation();
                  onRebuildIndex();
                }}
              >
                {rebuildingIndex ? t("flow_milvus_rebuild_running") : t("flow_milvus_rebuild")}
              </button>
            </div>
          )}

          {needsMilvusRebuild && milvusLockDetected && onClearMilvusLock && (
            <div className="flow-dep-row" onClick={(event) => event.stopPropagation()}>
              <span className="flow-dep-icon"><AlertIcon /></span>
              <div className="flow-dep-text">
                <span className="flow-dep-name">{t("flow_milvus_lock_detected")}</span>
              </div>
              <button
                type="button"
                className="flow-dep-button"
                disabled={clearingMilvusLock}
                onClick={(event) => {
                  event.stopPropagation();
                  onClearMilvusLock();
                }}
              >
                {clearingMilvusLock ? t("flow_milvus_clear_lock_running") : t("flow_milvus_clear_lock")}
              </button>
            </div>
          )}

          {meta.link && (
            id === "ask" && onClose ? (
              <button
                type="button"
                className={`flow-open-link ${meta.link.primary ? "flow-open-link--primary" : ""}`}
                onClick={(event) => { event.stopPropagation(); onClose(); }}
              >
                {t(meta.link.labelKey)}
                <span className="flow-open-arrow"><ArrowIcon /></span>
              </button>
            ) : (
              <Link
                href={meta.link.href}
                className={`flow-open-link ${meta.link.primary ? "flow-open-link--primary" : ""}`}
                onClick={(event) => event.stopPropagation()}
              >
                {t(meta.link.labelKey)}
                <span className="flow-open-arrow"><ArrowIcon /></span>
              </Link>
            )
          )}

          {/* 高级折叠槽位：始终是内容的最后一项，折叠按钮经 Portal 渲到此处。 */}
          <div ref={setAdvancedSlot} className="flow-node-advanced-slot" />
        </div>
      </div>

      <footer className="flow-inspector-foot">
        <nav aria-label={t("flow_inspector_neighbours")}>
          {neighbours.map((other) => (
            <button key={other} type="button" onClick={() => onSelect(other)}>{t(NODE_LABEL_KEYS[other])}</button>
          ))}
        </nav>
        <button
          type="button"
          className="flow-inspector-save"
          disabled={!dirty.canSave || saving}
          onClick={() => panelRef.current?.save()}
        >
          {saving ? t("flow_quick_saving") : t("flow_quick_save")}
        </button>
      </footer>
    </section>
  );
}
