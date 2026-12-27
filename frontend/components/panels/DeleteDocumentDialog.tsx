"use client";
import React, { useCallback, useState } from "react";
import { Button } from "@/components/ds/Button";
import { Modal } from "@/components/ds/Modal";
import { useToast } from "@/components/ui/Toast";
import type { KrDocument } from "@/lib/api";
import { deleteDocument } from "@/lib/documentsApi";
import { useI18n } from "@/lib/i18n";
import { notifyDocumentsChanged } from "@/lib/documentEvents";

/** 删除一篇本地论文的确认框：写出是哪一篇、会删掉什么。焦点先落在「取消」，误按回车不会删。 */
export function DeleteDocumentDialog({
  doc,
  onClose,
  onDeleted,
}: {
  doc: KrDocument;
  onClose: () => void;
  onDeleted: (docId: string) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [busy, setBusy] = useState(false);
  const title = doc.title || doc.filename || t("panel_untitled");
  const close = useCallback(() => { if (!busy) onClose(); }, [busy, onClose]);

  async function confirm() {
    setBusy(true);
    try {
      await deleteDocument(doc.doc_id);
      onDeleted(doc.doc_id);
      onClose();
      toast(t("documents_deleted_toast", { title }), "ok");
      notifyDocumentsChanged();
    } catch (err) {
      setBusy(false);
      toast(t("file_delete_failed_toast", { message: err instanceof Error ? err.message : String(err) }), "error");
    }
  }

  return (
    <Modal
      title={t("documents_delete_title")}
      icon="trash"
      onClose={close}
      width={420}
      height="auto"
      contentStyle={{ padding: "16px 18px" }}
      footer={
        <>
          <Button variant="ghost" size="sm" disabled={busy} onClick={onClose} autoFocus>
            {t("btn_cancel")}
          </Button>
          <Button variant="danger" size="sm" loading={busy} onClick={() => void confirm()}>
            {t("btn_delete")}
          </Button>
        </>
      }
    >
      <div style={{ fontSize: 13, fontWeight: 600, lineHeight: 1.45, color: "var(--heading)", overflowWrap: "anywhere" }}>
        {title}
      </div>
      <p style={{ margin: "8px 0 0", fontSize: 12, lineHeight: 1.6, color: "var(--fg-muted)" }}>
        {t("documents_delete_body")}
      </p>
    </Modal>
  );
}
