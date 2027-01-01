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

/** 认不出的主题名（包括已移除的旧主题）返回 null，由调用方退回默认。 */
export function resolveTheme(value: unknown): ThemeName | null {
  return THEMES.find((name) => name === value) ?? null;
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

/** 兜底同步 data-theme（正常情况下 layout 的内联脚本已在首帧设置）。 */
export function initColorTheme() {
  setColorTheme(getColorTheme());
}
