"use client";
import React, { useEffect, useRef, useState } from "react";
import Image from "next/image";
import { useConsole } from "@/lib/ConsoleContext";
import { Button } from "@/components/ds/Button";
import { Icon } from "@/components/ds/Icon";
import { useToast } from "@/components/ui/Toast";
import { useI18n } from "@/lib/i18n";
import { getCapabilities, getModelRuntime } from "@/lib/api";
import {
  deriveWorkflowStatus,
  extractEmbeddingIssue,
  type EmbeddingIssue,
  type WorkflowStatus,
} from "@/lib/flowHealth";
import { deriveModelStatus, type ModelStatus } from "@/lib/modelHealth";
import { Z } from "@/lib/zLayers";
import { useShellPlatform, WindowControls } from "./WindowControls";

/** 仅在窗口可见时按固定间隔轮询状态，切回可见立刻补刷一次。 */
function useVisiblePoll<T>(fetchStatus: () => Promise<T>, intervalMs: number, initial: T, fallback: T): T {
  const [value, setValue] = useState<T>(initial);
  useEffect(() => {
    let alive = true;
    let inFlight = false;
    const refresh = async () => {
      if (inFlight || document.hidden) return;
      inFlight = true;
      try {
        const next = await fetchStatus();
        if (alive) setValue(next);
      } catch {
        if (alive) setValue(fallback);
      } finally {
        inFlight = false;
      }
    };
    const onVisible = () => {
      if (!document.hidden) void refresh();
    };
    void refresh();
    const timer = window.setInterval(refresh, intervalMs);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      alive = false;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [fetchStatus, intervalMs, fallback]);
  return value;
}

type WorkflowHealthSnapshot = {
  status: WorkflowStatus;
  embeddingIssue: EmbeddingIssue | null;
};

const INITIAL_WORKFLOW: WorkflowHealthSnapshot = { status: "red", embeddingIssue: null };

const fetchWorkflowHealth = async (): Promise<WorkflowHealthSnapshot> => {
  const caps = await getCapabilities();
  return {
    status: deriveWorkflowStatus(caps),
    embeddingIssue: extractEmbeddingIssue(caps),
  };
};
// 模型驻留态单独轮询：节奏比能力探测慢一档，且这个端点绝不触发模型加载。
const fetchModelStatus = async (): Promise<ModelStatus> => deriveModelStatus(await getModelRuntime());

export function TopBar() {
  const platform = useShellPlatform();
  const { view, setView, openPrefs } = useConsole();
  const { t } = useI18n();
  const { toast } = useToast();
  const wfHealth = useVisiblePoll(fetchWorkflowHealth, 5000, INITIAL_WORKFLOW, INITIAL_WORKFLOW);
  const wfStatus = wfHealth.status;
  const embeddingIssue = wfHealth.embeddingIssue;
  const modelStatus = useVisiblePoll(fetchModelStatus, 8000, "green", "red");
  const toastedIssueRef = useRef<string | null>(null);

  useEffect(() => {
    if (!embeddingIssue || embeddingIssue.probeStatus === "background_ready") {
      toastedIssueRef.current = null;
      return;
    }
    const key = `${embeddingIssue.probeStatus}:${embeddingIssue.reason}`;
    if (toastedIssueRef.current === key) return;
    toastedIssueRef.current = key;
    toast(t("toast_embedding_degraded"), "error");
  }, [embeddingIssue, t, toast]);

  const flowButtonTitle = embeddingIssue
    ? `${t("topbar_embedding_degraded")}${embeddingIssue.reason ? `\n${embeddingIssue.reason}` : ""}`
    : undefined;

  // 桌面壳没有系统标题栏：顶栏空白处可拖动窗口、双击最大化（data-tauri-drag-region）。
  // macOS 的红绿灯嵌在左侧（tauri.macos.conf.json），这里给它们让出位置。
  return (
    <div
      className="fx-glass"
      data-tauri-drag-region
      style={{
        height: "var(--topbar-h)",
        flexShrink: 0,
        display: "flex",
        alignItems: "center",
        gap: 10,
        padding: platform === "mac" ? "0 14px 0 84px" : "0 14px",
        position: "relative",
        zIndex: Z.raised,
        // 工作台三个面板自带边框，顶栏分界线会和面板上沿挤在一起。
        ...(view === "workspace" ? { borderBottomColor: "transparent" } : null),
      }}
    >
      {/* Brand */}
      <Image
        src="/knowledge-arch-icon.svg"
        alt="Knowledge Arch"
        width={28}
        height={28}
        style={{ borderRadius: "var(--radius-md)", flexShrink: 0 }}
      />
      {/* 字标与落地页一致：Bitcount 点阵字体、全大写。 */}
      <span
        className="kr-wordmark"
        style={{
          fontFamily: "var(--font-bitcount), var(--font-mono)",
          fontSize: 17,
          fontWeight: 400,
          color: "var(--heading)",
          letterSpacing: 0,
          flexShrink: 0,
        }}
      >
        KNOWLEDGE ARCH
      </span>

      {/* 主窗口页面：工作台 / 数据流（数据流按钮保留健康呼吸光效）。 */}
      <span style={{ display: "flex", gap: 4, marginLeft: 12 }}>
        <Button
          data-tour="topbar-workspace"
          variant="tab"
          size="sm"
          active={view === "workspace"}
          style={{ height: 30, gap: 6 }}
          onClick={() => setView("workspace")}
        >
          <Icon name="book" size={14} /> {t("topbar_workspace")}
        </Button>
        <span className={`wf-pulse-${wfStatus}`} data-tour="topbar-flow">
          <Button
            variant="tab"
            size="sm"
            active={view === "flow"}
            title={flowButtonTitle}
            style={{ height: 30, gap: 6 }}
            onClick={() => setView("flow")}
          >
            <Icon name="flow" size={14} /> {t("topbar_workflow")}
          </Button>
        </span>
      </span>

      <span data-tauri-drag-region style={{ flex: 1, alignSelf: "stretch" }} />

      {/* 显存/模型驻留：与数据流共用 wf-pulse-* 呼吸光效，语义为「绿=已让出显存」。 */}
      <span className={`wf-pulse-${modelStatus}`}>
        <Button
          variant="tab"
          size="sm"
          style={{ height: 30, gap: 6 }}
          onClick={() => openPrefs("runtime", "local_models")}
        >
          <Icon name="chip" size={14} /> {t("topbar_models")}
        </Button>
      </span>
      <Button
        variant="tab"
        size="sm"
        style={{ height: 30, gap: 6 }}
        title={t("prefs_shortcut_hint")}
        onClick={() => openPrefs("general")}
      >
        <Icon name="settings" size={14} /> {t("topbar_preferences")}
      </Button>
      <WindowControls />
    </div>
  );
}
