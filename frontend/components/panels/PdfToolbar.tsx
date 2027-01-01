"use client";
/** PDF 阅读器的工具栏：翻页 | 单双页 | 缩放 | 查找、全屏。 */
import React from "react";
import { IconButton } from "@/components/ds/IconButton";
import { useI18n } from "@/lib/i18n";
import { spreadOf, stepSpread, type SpreadMode } from "@/lib/pdfLayout";

const ZOOM_STEP = 1.15;

function Divider() {
  return <span aria-hidden style={{ width: 1, height: 16, background: "var(--border)", margin: "0 4px" }} />;
}

const readout: React.CSSProperties = {
  fontSize: 11,
  color: "var(--fg-muted)",
  textAlign: "center",
  fontVariantNumeric: "tabular-nums",
};

export function PdfToolbar({
  page, pageCount, spread, scale, searchOpen, fullscreen,
  onGoToPage, onSpread, onZoom, onFitWidth, onToggleSearch, onToggleFullscreen,
}: {
  page: number;
  pageCount: number;
  spread: SpreadMode;
  scale: number;
  searchOpen: boolean;
  fullscreen: boolean;
  onGoToPage: (page: number) => void;
  onSpread: (mode: SpreadMode) => void;
  onZoom: (factor: number) => void;
  onFitWidth: () => void;
  onToggleSearch: () => void;
  onToggleFullscreen: () => void;
}) {
  const { t } = useI18n();
  const [first, last] = spreadOf(page, pageCount, spread);
  const prev = stepSpread(page, pageCount, spread, -1);
  const next = stepSpread(page, pageCount, spread, 1);
  const double = spread !== "single";
  return (
    <div
      role="toolbar"
      aria-label={t("pdf_toolbar")}
      style={{
        height: 38,
        flexShrink: 0,
        display: "flex",
        alignItems: "center",
        justifyContent: "flex-end",
        gap: 2,
        padding: "0 10px",
        borderBottom: "1px solid var(--border)",
        background: "var(--bg-inset)",
      }}
    >
      <IconButton name="chevL" label={t("pdf_prev_page")} style={{ opacity: prev ? 1 : 0.45 }}
        onClick={() => prev && onGoToPage(prev)} />
      <span style={{ ...readout, minWidth: double ? 62 : 46, fontFamily: "var(--font-mono)" }}>
        {first === last ? first : `${first}–${last}`}/{pageCount || "-"}
      </span>
      <IconButton name="chevR" label={t("pdf_next_page")} style={{ opacity: next ? 1 : 0.45 }}
        onClick={() => next && onGoToPage(next)} />
      <Divider />
      <IconButton name="spread" label={t(double ? "pdf_spread_off" : "pdf_spread_on")} active={double}
        onClick={() => onSpread(double ? "single" : "double")} />
      {double && (
        <IconButton name="spreadCover" label={t("pdf_spread_cover")} active={spread === "cover"}
          onClick={() => onSpread(spread === "cover" ? "double" : "cover")} />
      )}
      <Divider />
      <IconButton name="zoomOut" label={t("pdf_zoom_out")} onClick={() => onZoom(1 / ZOOM_STEP)} />
      <span style={{ ...readout, minWidth: 38 }}>{Math.round(scale * 100)}%</span>
      <IconButton name="zoomIn" label={t("pdf_zoom_in")} onClick={() => onZoom(ZOOM_STEP)} />
      <IconButton name="fitWidth" label={t("pdf_fit_width")} onClick={onFitWidth} />
      <Divider />
      <IconButton name="search" label={t("pdf_search")} active={searchOpen} onClick={onToggleSearch} />
      <IconButton name={fullscreen ? "minimize" : "maximize"} active={fullscreen}
        label={t(fullscreen ? "pdf_exit_fullscreen" : "pdf_fullscreen")} onClick={onToggleFullscreen} />
    </div>
  );
}
