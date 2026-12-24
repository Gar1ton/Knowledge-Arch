"use client";
/**
 * 欢迎页：首次启动（空库）时依次「选择语言 → 用 AI 助手完成配置」（或跳过进入首次使用引导）。
 */
import React, { useCallback, useEffect, useState } from "react";
import { getLibrarySummary } from "@/lib/api";
import { useI18n, type Lang } from "@/lib/i18n";
import { patchSetting } from "@/lib/settingsApi";
import { AgentSetupStep } from "./AgentSetup";
import { landing, LandingShell } from "./LandingShell";

const WELCOME_DONE_KEY = "ka-welcome-done";
const LANG_CHOSEN_KEY = "ka-lang-chosen";
const LANGS: { value: Lang; label: string; desc: "welcome_lang_zh_desc" | "welcome_lang_en_desc" }[] = [
  { value: "zh", label: "中文", desc: "welcome_lang_zh_desc" },
  { value: "en", label: "English", desc: "welcome_lang_en_desc" },
];

function readFlag(key: string): string {
  try { return localStorage.getItem(key) ?? ""; } catch { return ""; }
}

function writeFlag(key: string, value: string): void {
  try { localStorage.setItem(key, value); } catch { /* 隐私模式等：忽略 */ }
}

/** 是否需要显示欢迎页；null = 还在判断。 */
export function useWelcomeNeeded(epoch: number): [boolean | null, () => void] {
  const [needed, setNeeded] = useState<boolean | null>(null);
  useEffect(() => {
    let alive = true;
    getLibrarySummary()
      .then((s) => {
        if (!alive) return;
        setNeeded(s.document_count === 0 && readFlag(WELCOME_DONE_KEY) !== "1");
      })
      .catch(() => { if (alive) setNeeded(false); });
    return () => { alive = false; };
  }, [epoch]);
  const dismiss = useCallback(() => setNeeded(false), []);
  return [needed, dismiss];
}

function Arrow() {
  return (
    <svg className={landing.optionArrow} width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <line x1="5" y1="12" x2="19" y2="12" />
      <polyline points="12 5 19 12 12 19" />
    </svg>
  );
}

type Step = "language" | "assistant";

export function WelcomeScreen({ onDone }: { onDone: () => void }) {
  const { t, setLang } = useI18n();
  const [step, setStep] = useState<Step>(() => (
    readFlag(LANG_CHOSEN_KEY) === "1" ? "assistant" : "language"
  ));

  const finish = useCallback(() => {
    writeFlag(WELCOME_DONE_KEY, "1");
    onDone();
  }, [onDone]);

  const chooseLanguage = (value: Lang) => {
    setLang(value);
    writeFlag(LANG_CHOSEN_KEY, "1");
    // 以后端 settings.json 为准（随 R2 快照换机）；写失败不挡住欢迎页，本机界面已切换。
    void patchSetting("prefs.general.language", value).catch(() => undefined);
    setStep("assistant");
  };

  return (
    <LandingShell subtitle={t("landing_sub_welcome")} wide={step === "assistant"}>
      <section className={landing.card}>
        <div className={landing.body}>
          {step === "assistant" ? (
            <AgentSetupStep onDone={finish} />
          ) : (
            <>
              <h2 className={landing.heading}>{t("welcome_lang_title")}</h2>
              <p className={landing.text}>{t("welcome_lang_body")}</p>
              <div className={landing.langOptions}>
                {LANGS.map((item) => (
                  <button key={item.value} type="button" className={landing.option} lang={item.value}
                    onClick={() => chooseLanguage(item.value)}>
                    <span className={landing.optionText}>
                      <strong>{item.label}</strong>
                      <span>{t(item.desc)}</span>
                    </span>
                    <Arrow />
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      </section>
    </LandingShell>
  );
}
