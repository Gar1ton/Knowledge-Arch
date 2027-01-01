"use client";
import React from "react";
import { Button } from "@/components/ds/Button";
import { Modal } from "@/components/ds/Modal";
import { useI18n } from "@/lib/i18n";

/** 对话栏的确认框：一句说明、几行「名称—数值」、一条提醒，下面是取消与操作按钮。 */
export function FactsDialog({
  title,
  body,
  rows,
  warning,
  busy,
  onCancel,
  children,
}: React.PropsWithChildren<{
  title: string;
  body: string;
  rows: [label: string, value: string][];
  warning?: string;
  busy?: boolean;
  onCancel: () => void;
}>) {
  const { t } = useI18n();
  return (
    <Modal
      title={title}
      onClose={() => { if (!busy) onCancel(); }}
      width={430}
      height="auto"
      contentStyle={{ padding: 18, display: "flex", flexDirection: "column", gap: 14 }}
      footer={
        <>
          <Button variant="ghost" size="sm" disabled={busy} onClick={onCancel}>{t("btn_cancel")}</Button>
          {children}
        </>
      }
    >
      <p style={{ margin: 0, fontSize: 12, lineHeight: 1.6, color: "var(--fg-muted)" }}>{body}</p>
      <div style={{ background: "var(--surface)", border: "1px solid var(--border)", borderRadius: 10, overflow: "hidden" }}>
        {rows.map(([label, value], i) => (
          <div
            key={label}
            style={{
              display: "flex", justifyContent: "space-between", gap: 12, padding: "8px 14px",
              fontSize: 12, borderTop: i > 0 ? "1px solid var(--border)" : undefined,
            }}
          >
            <span style={{ flexShrink: 0, color: "var(--fg-muted)" }}>{label}</span>
            <span style={{ fontWeight: 600, color: "var(--fg)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {value}
            </span>
          </div>
        ))}
      </div>
      {warning && (
        <div
          style={{
            fontSize: 12, lineHeight: 1.6, color: "var(--warn)", borderRadius: 8, padding: "8px 12px",
            background: "color-mix(in srgb, var(--warn) 10%, transparent)",
            border: "1px solid color-mix(in srgb, var(--warn) 30%, transparent)",
          }}
        >
          {warning}
        </div>
      )}
    </Modal>
  );
}
