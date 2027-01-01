"use client";

// 明暗模式（light/dark/system）继续由 next-themes 管理，这里仅转发。
export { useTheme } from "next-themes";

// ─── 命名主题（色彩主题，与明暗模式正交） ─────────────────────
// 每套主题在 ds-tokens.css 中定义亮/暗双模式的完整种子变量；
// html 的 data-theme 属性恒被设置，首帧由 app/layout.tsx 内联脚本写入。

export type ThemeName = "graphite" | "mist" | "plum";

export const THEMES: readonly ThemeName[] = ["graphite", "mist", "plum"];

const DEFAULT_THEME: ThemeName = "graphite";

const THEME_KEY = "kr-theme";

/** 3.2.0 及以前的 6 套主题 → 观感最接近的新主题。本机缓存与后端设置里可能还是旧名字。 */
const RENAMED: Readonly<Record<string, ThemeName>> = {
  nox: "graphite",
  juno: "graphite",
  augustus: "graphite",
  selune: "mist",
  venus: "plum",
  folio: "plum",
};

// 旧版换肤系统遗留键：kr-palette（旧 data-palette 预设名）、kr-hue/sat/light（HSL 滑杆）
const LEGACY_KEYS = ["kr-palette", "kr-hue", "kr-sat", "kr-light"] as const;

/** 主题名（含旧名）→ 现在的主题；认不出返回 null。 */
export function resolveTheme(value: unknown): ThemeName | null {
  const name = String(value ?? "");
  return (THEMES as readonly string[]).includes(name) ? name as ThemeName : RENAMED[name] ?? null;
}

export function getColorTheme(): ThemeName {
  if (typeof localStorage === "undefined") return DEFAULT_THEME;
  return resolveTheme(localStorage.getItem(THEME_KEY)) ?? DEFAULT_THEME;
}

export function setColorTheme(t: ThemeName) {
  if (typeof document !== "undefined") {
    document.documentElement.setAttribute("data-theme", t);
  }
  if (typeof localStorage !== "undefined") {
    localStorage.setItem(THEME_KEY, t);
  }
}

export function initColorTheme() {
  if (typeof localStorage === "undefined" || typeof document === "undefined") return;

  // 迁移：kr-theme 缺失时看更早的 kr-palette；旧主题名换成新的。
  const saved = localStorage.getItem(THEME_KEY) ?? localStorage.getItem("kr-palette");
  localStorage.setItem(THEME_KEY, resolveTheme(saved) ?? DEFAULT_THEME);

  // 清理旧键与旧版可能残留的行内 HSL 变量（行内样式优先级高于任何样式表，必须显式移除）
  for (const k of LEGACY_KEYS) localStorage.removeItem(k);
  const style = document.documentElement.style;
  style.removeProperty("--accent-h");
  style.removeProperty("--accent-s");
  style.removeProperty("--accent-l");

  // 兜底同步属性（正常情况下 layout 内联脚本已在首帧设置）
  setColorTheme(getColorTheme());
}
