"use client";
import React from "react";
import { Badge } from "@/components/ds/Badge";
import { Icon } from "@/components/ds/Icon";
import type { AskSource } from "@/lib/api";
import { basisKey } from "@/lib/externalApi";
import { useI18n } from "@/lib/i18n";
import { pageText } from "@/lib/pageText";

// ─── SourceMini card ──────────────────────────────────────────

export function SourceMini({ s, onClick }: { s: AskSource; onClick: () => void }) {
  const { t } = useI18n();
  const page = pageText(s.pages, s.page_labels);
  return (
    <div
      onClick={onClick}
      style={{
        display: "flex",
        gap: 7,
        padding: "7px 9px",
        borderRadius: "var(--radius-md)",
        border: "1px solid var(--border)",
        background: "var(--surface)",
        cursor: "pointer",
        marginTop: 6,
      }}
    >
      <span
        style={{
          width: 16,
          height: 16,
          flexShrink: 0,
          borderRadius: "50%",
          // 与正文里的引用编号同一个样子，一眼对得上。
          background: "var(--accent-soft)",
          color: "var(--accent)",
          fontSize: 9.5,
          fontWeight: 700,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        {s.n}
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <span
            title={s.title}
            style={{
              flex: 1,
              minWidth: 0,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
              fontSize: 11,
              fontWeight: 600,
              color: "var(--heading)",
            }}
          >
            {s.title}
          </span>
          {s.metadata?.chunk_kind === "figure" && (
            // 图块：来源是图表（标题 + 识图描述 + 图内文字），不是正文段落。
            <span
              title={s.metadata.figure_label || "Figure"}
              style={{
                display: "inline-flex", alignItems: "center", gap: 3, flexShrink: 0,
                fontSize: 9.5, fontWeight: 600, color: "var(--fg-muted)",
              }}
            >
              <Icon name="image" size={10} />
              {s.metadata.figure_label || "Figure"}
              {page && ` · ${page}`}
            </span>
          )}
          {s.origin === "external" && (
            // 3.0.0 外部来源：点它打开来源栏（没有库内原文可跳）；标出给出原文的工具与位置。
            <Badge tone="external">
              <Icon name="globe" size={9} /> {s.source_id} · {s.basis ? t(basisKey(s.basis)) : s.tool}{page && ` · ${page}`}
            </Badge>
          )}
          {s.rrf_score != null && (
            <span style={{ fontSize: 9.5, fontFamily: "var(--font-mono)", color: "var(--fg-subtle)" }}>
              RRF {s.rrf_score.toFixed(4)}
            </span>
          )}
        </div>
        <p
          style={{
            margin: "3px 0 0",
            fontSize: 10.5,
            lineHeight: 1.5,
            color: "var(--fg-muted)",
            display: "-webkit-box",
            WebkitLineClamp: 2,
            WebkitBoxOrient: "vertical",
            overflow: "hidden",
          }}
        >
          {s.text}
        </p>
      </div>
    </div>
  );
}

