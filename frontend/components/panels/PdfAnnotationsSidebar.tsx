"use client";
/** PDF 阅读器右侧的 Zotero 批注列表；点一条跳到那一页。 */
import React from "react";
import type { ZoteroAnnotation } from "@/lib/api";

export function annotationPage(annotation: ZoteroAnnotation): number | null {
  if (typeof annotation.page === "number") return annotation.page;
  if (typeof annotation.position?.pageIndex === "number") return annotation.position.pageIndex + 1;
  return null;
}

export const PdfAnnotationsSidebar = React.memo(function PdfAnnotationsSidebar({
  annotations,
  onJump,
}: {
  annotations: ZoteroAnnotation[];
  onJump: (page: number) => void;
}) {
  return (
    <aside
      style={{
        width: 260,
        flexShrink: 0,
        borderLeft: "1px solid var(--border)",
        background: "var(--surface)",
        overflow: "auto",
        padding: 12,
      }}
    >
      <div style={{ fontSize: 11, fontWeight: 700, color: "var(--fg-muted)", marginBottom: 9 }}>
        Annotations · {annotations.length}
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        {annotations.map((ann) => {
          const page = annotationPage(ann);
          return (
            <button
              key={ann.id}
              type="button"
              onClick={() => page != null && onJump(page)}
              style={{
                width: "100%",
                textAlign: "left",
                border: "1px solid var(--border)",
                borderLeft: `3px solid ${ann.color || "var(--ann-yellow)"}`,
                borderRadius: "var(--radius-sm)",
                background: "var(--bg-inset)",
                padding: "8px 9px",
                cursor: page != null ? "pointer" : "default",
                fontFamily: "var(--font-sans)",
              }}
            >
              <div style={{ fontSize: 10.5, color: "var(--fg-subtle)", marginBottom: 4 }}>
                {page != null ? `p.${page}` : "PDF"} · {ann.type || "annotation"}
              </div>
              <div style={{ fontSize: 11.5, lineHeight: 1.45, color: "var(--fg)" }}>
                {ann.text || ann.comment || "Annotation"}
              </div>
            </button>
          );
        })}
      </div>
    </aside>
  );
});
