"use client";
import React from "react";

/** 进度栏每一行底部的小按钮（暂停 / 继续 / 取消）。 */
export function RowButton({
  onClick,
  label,
  primary,
  disabled,
}: {
  onClick: () => void;
  label: string;
  primary?: boolean;
  disabled?: boolean;
}) {
  return (
    <button
      onClick={onClick}
      disabled={disabled}
      style={{
        flex: 1, padding: "3px 0", fontSize: 11, fontWeight: primary ? 600 : 500,
        background: primary ? "var(--accent)" : "transparent",
        color: primary ? "var(--accent-fg)" : "var(--fg-muted)",
        border: primary ? "none" : "1px solid var(--border)",
        borderRadius: 999, cursor: disabled ? "default" : "pointer",
        opacity: disabled ? 0.6 : 1,
      }}
    >
      {label}
    </button>
  );
}
