import React from "react";

type Tone = "neutral" | "ok" | "warn" | "danger" | "external";

interface BadgeProps {
  tone?: Tone;
  children: React.ReactNode;
  style?: React.CSSProperties;
}

const TONES: Record<Tone, { bg: string; fg: string }> = {
  neutral: { bg: "var(--bg-inset)", fg: "var(--fg-muted)" },
  ok:      { bg: "var(--ok-soft)", fg: "var(--ok)" },
  warn:    { bg: "var(--warn-soft)", fg: "var(--warn)" },
  danger:  { bg: "var(--danger-soft)", fg: "var(--danger)" },
  // 分类色：来自库外的文献。
  external: { bg: "var(--cat-external-soft)", fg: "var(--cat-external)" },
};

export function Badge({ tone = "neutral", children, style }: BadgeProps) {
  const t = TONES[tone];
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 4,
        fontSize: 10.5,
        fontWeight: 600,
        padding: "1.5px 7px",
        borderRadius: "var(--radius-sm)",
        background: t.bg,
        color: t.fg,
        whiteSpace: "nowrap",
        ...style,
      }}
    >
      {children}
    </span>
  );
}
