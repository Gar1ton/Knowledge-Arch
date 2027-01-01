"use client";
import React from "react";
import { Button } from "@/components/ds/Button";
import { useI18n } from "@/lib/i18n";
import type { FullTextConfirmation } from "@/lib/api";
import { FactsDialog } from "./chat/FactsDialog";

/**
 * 全文检索的「超阈值」确认框。
 *
 * 触发条件由**后端**判定（`/api/ask` 返回 409 `fulltext_confirmation_required`），本组件
 * 只负责把 409 体里的数字如实展示出来——阈值与字符数都来自服务端，前端不复制这些规则。
 */
export function FullTextConfirmDialog({
  info,
  running,
  onConfirm,
  onCancel,
}: {
  info: FullTextConfirmation;
  running?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const nf = new Intl.NumberFormat();
  const rows: [string, string][] = [
    [t("chat_fulltext_doc"), info.title],
    [t("chat_fulltext_chars"), nf.format(info.total_chars)],
    [t("chat_fulltext_est_tokens"), `≈ ${nf.format(info.estimated_tokens)}`],
    [t("chat_fulltext_threshold"), nf.format(info.threshold_chars)],
  ];

  return (
    // 提醒如实说明：超出模型上下文时这次生成会失败，不会悄悄截断成半篇答案。
    <FactsDialog title={t("chat_fulltext_confirm_title")} body={t("chat_fulltext_confirm_body")} rows={rows}
      warning={t("chat_fulltext_context_warning")} busy={running} onCancel={onCancel}>
      <Button size="sm" loading={running} onClick={onConfirm}>{t("chat_fulltext_confirm_btn")}</Button>
    </FactsDialog>
  );
}
