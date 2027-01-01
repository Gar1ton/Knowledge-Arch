"use client";
/**
 * 偏好设置窗口（替代旧的设置弹窗）：七个分组，菜单 Preferences…（⌘, / Ctrl+,）打开。
 * 数据流节点的设置不在这里，在主窗口「数据流」页的各节点上。
 */
import React, { useCallback, useEffect, useRef } from "react";
import { Icon } from "@/components/ds/Icon";
import { Modal } from "@/components/ds/Modal";
import { useToast } from "@/components/ui/Toast";
import { inDesktopShell } from "@/lib/backend";
import { useConsole, type PrefsGroup, type PrefsSection } from "@/lib/ConsoleContext";
import { useI18n, type I18nKey } from "@/lib/i18n";
import { patchSetting } from "@/lib/settingsApi";
import {
  AppearanceGroup,
  AssistantGroup,
  ComponentsGroup,
  DiagnosticsGroup,
  GeneralGroup,
  LocalModelsGroup,
  StorageGroup,
  UpdateGroup,
  restartService,
} from "./PrefsGroups";
import { BackupGroup } from "./BackupGroup";
import { WipeDataCard } from "./WipeDataField";

type Section = { id: PrefsSection; labelKey: I18nKey };

/** 左栏分组；内容长的分组列出小节，选中该组时展开，点了滚到那一节。 */
const GROUPS: { id: PrefsGroup; labelKey: I18nKey; icon: string; sections?: Section[] }[] = [
  { id: "general", labelKey: "prefs_group_general", icon: "settings" },
  { id: "appearance", labelKey: "prefs_group_appearance", icon: "sun" },
  { id: "assistant", labelKey: "prefs_group_assistant", icon: "sparkle" },
  {
    id: "data", labelKey: "prefs_group_data", icon: "db",
    sections: [
      { id: "storage", labelKey: "prefs_group_storage" },
      { id: "backup", labelKey: "prefs_group_backup" },
    ],
  },
  {
    id: "runtime", labelKey: "prefs_group_runtime", icon: "layers",
    sections: [
      { id: "components", labelKey: "prefs_group_components" },
      { id: "local_models", labelKey: "prefs_group_local_models" },
      { id: "update", labelKey: "update_title" },
      { id: "diagnostics", labelKey: "prefs_group_diagnostics" },
    ],
  },
];

const navButton = (active: boolean): React.CSSProperties => ({
  display: "flex", alignItems: "center", gap: 9, width: "100%", borderRadius: "var(--radius-md)", border: "none",
  textAlign: "left", cursor: "pointer", fontFamily: "var(--font-sans)", marginBottom: 2,
  background: active ? "var(--accent-soft)" : "transparent",
});

/** 一个小节：滚动定位的锚点。 */
function Anchor({ id, children }: { id: PrefsSection; children: React.ReactNode }) {
  return <section data-prefs-section={id} style={{ scrollMarginTop: 18 }}>{children}</section>;
}

export function PreferencesWindow() {
  const { prefsGroup, prefsSection, openPrefs, closePrefs } = useConsole();
  const bodyRef = useRef<HTMLDivElement>(null);
  const { t } = useI18n();
  const { toast } = useToast();

  const saveQuietly = useCallback((key: string, value: unknown) => {
    patchSetting(key, value).catch(() => undefined);
  }, []);

  const restart = useCallback(async () => {
    toast(t("flow_restart_running"), "info");
    await restartService();
  }, [t, toast]);

  // 换组回到顶部；带小节时滚到小节。上面的小节加载完会把它往下推，头两秒内随内容变化重新对准，用户一滚动就停。
  useEffect(() => {
    const body = bodyRef.current;
    if (!body || prefsGroup === null) return;
    const align = () => {
      const target = prefsSection && body.querySelector(`[data-prefs-section="${prefsSection}"]`);
      if (target) target.scrollIntoView({ block: "start" });
      else body.scrollTop = 0;
    };
    align();
    if (!prefsSection || !body.firstElementChild) return;
    const observer = new ResizeObserver(align);
    for (const el of body.children) observer.observe(el);
    const stop = () => observer.disconnect();
    const timer = window.setTimeout(stop, 2000);
    body.addEventListener("wheel", stop, { once: true, passive: true });
    body.addEventListener("pointerdown", stop, { once: true });
    return () => {
      stop();
      window.clearTimeout(timer);
      body.removeEventListener("wheel", stop);
      body.removeEventListener("pointerdown", stop);
    };
  }, [prefsGroup, prefsSection]);

  if (prefsGroup === null) return null;

  return (
    <Modal title={t("prefs_title")} icon="settings" onClose={closePrefs} width={940}>
      <div style={{ display: "flex", height: "100%" }}>
        <nav style={{ width: 172, flexShrink: 0, borderRight: "1px solid var(--border)", background: "var(--surface)", padding: 10 }}>
          {GROUPS.map((g) => {
            const active = prefsGroup === g.id;
            return (
              <React.Fragment key={g.id}>
                <button
                  type="button"
                  aria-current={active ? "page" : undefined}
                  onClick={() => openPrefs(g.id)}
                  style={{
                    ...navButton(active), padding: "8px 10px", fontSize: 13, fontWeight: active ? 600 : 450,
                    color: active ? "var(--accent)" : "var(--fg-muted)",
                  }}
                >
                  <Icon name={g.icon} size={15} /> {t(g.labelKey)}
                </button>
                {active && g.sections?.map((section) => (
                  <button
                    key={section.id}
                    type="button"
                    onClick={() => {
                      openPrefs(g.id, section.id);
                      // 再点同一节时状态没变，上面的 effect 不会重跑，这里直接滚过去。
                      bodyRef.current?.querySelector(`[data-prefs-section="${section.id}"]`)?.scrollIntoView({ block: "start" });
                    }}
                    style={{ ...navButton(false), padding: "5px 10px 5px 34px", fontSize: 12, color: "var(--fg-muted)" }}
                  >
                    {t(section.labelKey)}
                  </button>
                ))}
              </React.Fragment>
            );
          })}
        </nav>
        <div ref={bodyRef} style={{ flex: 1, overflow: "auto", padding: "18px 22px", minHeight: 0 }}>
          {prefsGroup === "general" && <GeneralGroup />}
          {prefsGroup === "appearance" && <AppearanceGroup onSaveSetting={saveQuietly} />}
          {prefsGroup === "assistant" && <AssistantGroup />}
          {prefsGroup === "data" && (
            <>
              <Anchor id="storage"><StorageGroup /></Anchor>
              <Anchor id="backup"><BackupGroup /></Anchor>
              {inDesktopShell() && <WipeDataCard />}
            </>
          )}
          {prefsGroup === "runtime" && (
            <>
              <Anchor id="components"><ComponentsGroup onRestart={() => void restart()} /></Anchor>
              <Anchor id="local_models"><LocalModelsGroup /></Anchor>
              <Anchor id="update"><UpdateGroup /></Anchor>
              <Anchor id="diagnostics"><DiagnosticsGroup onRestart={() => void restart()} /></Anchor>
            </>
          )}
        </div>
      </div>
    </Modal>
  );
}
