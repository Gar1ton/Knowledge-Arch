"use client";
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { IconButton } from "@/components/ds/IconButton";
import { ZoteroAnnotation } from "@/lib/api";
import { apiUrl, authHeaders } from "@/lib/backend";
import { useI18n } from "@/lib/i18n";
import type { CiteTarget } from "@/lib/ConsoleContext";
import { candidatePages, locateChunk } from "@/lib/pdfLocate";
import { PdfRenderQueue } from "@/lib/pdfRenderQueue";
import { buildPageText, findMatches, hasSearchableText, type PdfMatch, type PdfPageText } from "@/lib/pdfSearch";
import { Z } from "@/lib/zLayers";
import {
  PdfPageView,
  type PageCite,
  type PageHighlight,
  type PdfDocument,
  type PdfPage,
  type PdfTextContent,
  type TextLayerCtor,
} from "./PdfPage";
import { PdfSearchBar } from "./PdfSearchBar";
import styles from "./PdfPage.module.css";

interface PdfViewerProps {
  docId: string;
  annotations: ZoteroAnnotation[];
  /** 要定位的引用（属于本文档时才传）；处理完（定位到或退回跳页）后调用 onLocateHandled。 */
  locate?: CiteTarget | null;
  onLocateHandled?: () => void;
  /** 定位不到原文时，提示条里「在 MD 中查看该段」。 */
  onViewInMd?: (target: CiteTarget) => void;
}

/** 当前引用定位的结果；保留到下一次跳转或换文档（pdfUrl 变化即失效）。 */
type CiteState = {
  pdfUrl: string;
  target: CiteTarget;
  /** exact = 文字或图框定位到；page = 只跳到页并提示。 */
  status: "exact" | "page";
  matches: PdfMatch[];
  box: { page: number; bbox: number[] } | null;
  page: number;
};

type PageSize = { width: number; height: number };

type PdfDocumentSource = {
  // 桌面壳与后端不同源，传完整 apiUrl + Authorization 请求头，配合服务端 Range 分片按页流式加载。
  url: string;
  httpHeaders?: Record<string, string>;
  rangeChunkSize?: number;
  disableAutoFetch?: boolean;
  disableStream?: boolean;
  // pdfjs v6 把 JBIG2/JPEG2000 解码器迁到 WASM，扫描件 PDF 需要这些资源 URL 才能渲染图像。
  wasmUrl?: string;
  cMapUrl?: string;
  cMapPacked?: boolean;
  standardFontDataUrl?: string;
};

type PdfJsModule = {
  GlobalWorkerOptions: { workerSrc: string };
  TextLayer: TextLayerCtor;
  getDocument: (source: PdfDocumentSource) => { promise: Promise<PdfDocument>; destroy?: () => void };
};

type PdfLoadState = {
  pdfUrl: string;
  pdf: PdfDocument | null;
  textLayer: TextLayerCtor | null;
  pageCount: number;
  defaultSize: PageSize;
  loading: boolean;
  error: string;
};

type PageState = {
  pdfUrl: string;
  page: number;
};

const MIN_SCALE = 0.5;
const MAX_SCALE = 2.4;
const SCALE_STEP = 0.15;
const DEFAULT_PAGE_SIZE: PageSize = { width: 595, height: 842 };
/** 视口上下预渲染缓冲区：约 1–2 页，滚动平顺且仅保留极少 Canvas 在显存中。 */
const IO_ROOT_MARGIN = "900px 0px";
const SEARCH_DEBOUNCE_MS = 200;
const NO_HIGHLIGHTS: PageHighlight[] = [];
const NO_MATCHES: PdfMatch[] = [];
const INITIAL_VISIBLE_PAGES = new Set<number>([1, 2]);

type SearchStatus = "idle" | "searching" | "done" | "no_text";

let pdfjsPromise: Promise<PdfJsModule> | null = null;
function loadPdfJs(): Promise<PdfJsModule> {
  if (!pdfjsPromise) {
    pdfjsPromise = import("pdfjs-dist").then((mod) => {
      const pdfjs = mod as unknown as PdfJsModule;
      pdfjs.GlobalWorkerOptions.workerSrc = new URL(
        "pdfjs-dist/build/pdf.worker.mjs",
        import.meta.url,
      ).toString();
      return pdfjs;
    });
  }
  return pdfjsPromise;
}

function computeFitScale(viewportWidth: number, naturalWidth: number): number {
  const availableWidth = Math.max(320, viewportWidth - 46);
  const raw = Math.max(MIN_SCALE, Math.min(MAX_SCALE, availableWidth / naturalWidth));
  return Number(raw.toFixed(2));
}

function isInvalidPdfError(err: unknown): boolean {
  if (!(err instanceof Error)) return false;
  return err.name === "InvalidPDFException" || err.message.includes("Invalid PDF structure");
}

/** 二分查找最靠近视口上三分之一处的页码（O(log N)，不触发 getBoundingClientRect 回流）。 */
function findClosestPage(
  viewport: HTMLDivElement,
  pages: Record<number, HTMLDivElement | null>,
  pageCount: number,
  fallback: number,
): number {
  if (pageCount <= 1) return 1;
  const anchor = viewport.scrollTop + viewport.clientHeight * 0.35;
  let lo = 1;
  let hi = pageCount;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const el = pages[mid];
    if (!el) return fallback;
    if (el.offsetTop + el.offsetHeight < anchor) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  return lo;
}

export function PdfViewer({ docId, annotations, locate, onLocateHandled, onViewInMd }: PdfViewerProps) {
  const { t } = useI18n();
  const [scale, setScale] = useState(1);
  // 全屏 = 阅读器铺满整个应用窗口（不是系统 F11 全屏）；Esc 或再点一次退出。
  const [fullscreen, setFullscreen] = useState(false);
  const pagesRef = useRef<Record<number, HTMLDivElement | null>>({});
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const [renderQueue] = useState(() => new PdfRenderQueue(2));

  const pdfUrl = useMemo(
    () => `/api/documents/${encodeURIComponent(docId)}/raw?disposition=inline`,
    [docId],
  );
  const [loadState, setLoadState] = useState<PdfLoadState>(() => ({
    pdfUrl,
    pdf: null,
    textLayer: null,
    pageCount: 0,
    defaultSize: DEFAULT_PAGE_SIZE,
    loading: true,
    error: "",
  }));
  const [pageState, setPageState] = useState<PageState>(() => ({ pdfUrl, page: 1 }));
  const [pageSizesState, setPageSizesState] = useState<{ pdfUrl: string; sizes: Record<number, PageSize> }>(() => ({
    pdfUrl,
    sizes: {},
  }));
  const [visibleState, setVisibleState] = useState<{ pdfUrl: string; pages: Set<number> }>(() => ({
    pdfUrl,
    pages: INITIAL_VISIBLE_PAGES,
  }));

  const isCurrentPdf = loadState.pdfUrl === pdfUrl;
  const pdf = isCurrentPdf ? loadState.pdf : null;
  const textLayerCtor = isCurrentPdf ? loadState.textLayer : null;
  const pageCount = isCurrentPdf ? loadState.pageCount : 0;
  const defaultSize = isCurrentPdf ? loadState.defaultSize : DEFAULT_PAGE_SIZE;
  const loading = isCurrentPdf ? loadState.loading : true;
  const error = isCurrentPdf ? loadState.error : "";
  const currentPage = pageState.pdfUrl === pdfUrl ? pageState.page : 1;
  const pageSizes = pageSizesState.pdfUrl === pdfUrl ? pageSizesState.sizes : {};
  const visiblePages = visibleState.pdfUrl === pdfUrl ? visibleState.pages : INITIAL_VISIBLE_PAGES;

  const currentPageRef = useRef(currentPage);
  useEffect(() => {
    currentPageRef.current = currentPage;
  }, [currentPage]);

  const setCurrentPage = useCallback<React.Dispatch<React.SetStateAction<number>>>(
    (updater) => {
      setPageState((current) => {
        const base = current.pdfUrl === pdfUrl ? current.page : 1;
        const page = typeof updater === "function" ? updater(base) : updater;
        return { pdfUrl, page };
      });
    },
    [pdfUrl],
  );

  // ── 载入文档（Range 流式 + 首帧即算好适应宽度，避免 scale=1 → fitWidth 二次全页重绘）──
  useEffect(() => {
    let cancelled = false;
    let loadingTask: { promise: Promise<PdfDocument>; destroy?: () => void } | null = null;
    pagesRef.current = {};

    async function loadPdf() {
      try {
        const [pdfjs, url, httpHeaders] = await Promise.all([
          loadPdfJs(),
          apiUrl(pdfUrl),
          authHeaders(),
        ]);
        if (cancelled) return;
        loadingTask = pdfjs.getDocument({
          url,
          httpHeaders,
          rangeChunkSize: 65536,
          disableAutoFetch: true,
          disableStream: false,
          wasmUrl: "/pdfjs/wasm/",
          cMapUrl: "/pdfjs/cmaps/",
          cMapPacked: true,
          standardFontDataUrl: "/pdfjs/standard_fonts/",
        });
        const doc = await loadingTask.promise;
        if (cancelled) {
          await doc.destroy?.();
          return;
        }
        let nextDefaultSize = DEFAULT_PAGE_SIZE;
        if (doc.numPages > 0) {
          const firstPage = await doc.getPage(1);
          if (cancelled) {
            await doc.destroy?.();
            return;
          }
          const natural = firstPage.getViewport({ scale: 1 });
          nextDefaultSize = { width: natural.width, height: natural.height };
          const viewport = viewportRef.current;
          if (viewport && viewport.clientWidth > 0) {
            setScale(computeFitScale(viewport.clientWidth, natural.width));
          }
        }
        setLoadState({
          pdfUrl,
          pdf: doc,
          textLayer: pdfjs.TextLayer ?? null,
          pageCount: doc.numPages,
          defaultSize: nextDefaultSize,
          loading: false,
          error: "",
        });
      } catch (err) {
        if (!cancelled) {
          setLoadState({
            pdfUrl,
            pdf: null,
            textLayer: null,
            pageCount: 0,
            defaultSize: DEFAULT_PAGE_SIZE,
            loading: false,
            error: isInvalidPdfError(err)
              ? t("pdf_not_a_pdf")
              : err instanceof Error
                ? err.message
                : "PDF load failed",
          });
        }
      }
    }

    void loadPdf();
    return () => {
      cancelled = true;
      loadingTask?.destroy?.();
    };
  }, [pdfUrl, t]);

  // ── 视口观察器：只挂载进入缓冲区（±900px）的页面 ────────────
  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport || !pdf || pageCount <= 0 || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        setVisibleState((prev) => {
          const base = prev.pdfUrl === pdfUrl ? prev.pages : new Set<number>();
          let changed = prev.pdfUrl !== pdfUrl;
          let next = base;
          for (const entry of entries) {
            const num = Number((entry.target as HTMLElement).dataset.page);
            if (!num) continue;
            if (entry.isIntersecting) {
              if (!next.has(num)) {
                if (next === base) next = new Set(base);
                next.add(num);
                changed = true;
              }
            } else if (next.has(num)) {
              if (next === base) next = new Set(base);
              next.delete(num);
              changed = true;
            }
          }
          return changed ? { pdfUrl, pages: next } : prev;
        });
      },
      { root: viewport, rootMargin: IO_ROOT_MARGIN },
    );
    for (let p = 1; p <= pageCount; p++) {
      const el = pagesRef.current[p];
      if (el) observer.observe(el);
    }
    return () => observer.disconnect();
  }, [pdf, pdfUrl, pageCount, fullscreen]);

  const scrollToPage = useCallback((page: number) => {
    const clamped = Math.max(1, Math.min(pageCount || page, page));
    setCurrentPage(clamped);
    pagesRef.current[clamped]?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [pageCount, setCurrentPage]);

  const fitWidth = useCallback(() => {
    const viewport = viewportRef.current;
    if (!viewport || !pdf) return;
    setScale(computeFitScale(viewport.clientWidth, defaultSize.width));
  }, [pdf, defaultSize.width]);

  // 仅切换全屏时（视口宽度变了）重新适应宽度；首次打开已在 loadPdf 中算好。
  const prevFullscreenRef = useRef(fullscreen);
  useEffect(() => {
    if (prevFullscreenRef.current === fullscreen) return;
    prevFullscreenRef.current = fullscreen;
    if (!pdf) return;
    const frame = requestAnimationFrame(fitWidth);
    return () => cancelAnimationFrame(frame);
  }, [pdf, fitWidth, fullscreen]);

  useEffect(() => {
    if (!fullscreen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setFullscreen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [fullscreen]);

  // rAF 节流的滚动页码追踪，避免滚轮每帧触发全量 DOM 回流。
  const scrollRafRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (scrollRafRef.current != null) cancelAnimationFrame(scrollRafRef.current);
  }, []);
  const handleViewportScroll = useCallback(() => {
    if (scrollRafRef.current != null) return;
    scrollRafRef.current = requestAnimationFrame(() => {
      scrollRafRef.current = null;
      const viewport = viewportRef.current;
      if (!viewport || pageCount <= 0) return;
      const closest = findClosestPage(viewport, pagesRef.current, pageCount, currentPageRef.current);
      if (closest !== currentPageRef.current) setCurrentPage(closest);
    });
  }, [pageCount, setCurrentPage]);

  // ── 共享页面文字内容缓存（文字层 + 查找 + 引用定位复用同一份 Promise）──
  const rawTextCacheRef = useRef<{ pdfUrl: string; pages: Map<number, Promise<PdfTextContent>> }>({
    pdfUrl: "",
    pages: new Map(),
  });
  const getRawTextContent = useCallback(
    (pageNumber: number, page: PdfPage): Promise<PdfTextContent> => {
      if (rawTextCacheRef.current.pdfUrl !== pdfUrl) {
        rawTextCacheRef.current = { pdfUrl, pages: new Map() };
      }
      const cache = rawTextCacheRef.current.pages;
      let promise = cache.get(pageNumber);
      if (!promise) {
        promise = page.getTextContent().catch((err) => {
          cache.delete(pageNumber);
          throw err;
        });
        cache.set(pageNumber, promise);
      }
      return promise;
    },
    [pdfUrl],
  );

  const pageTextCacheRef = useRef<{ pdfUrl: string; pages: Map<number, PdfPageText> }>({
    pdfUrl: "",
    pages: new Map(),
  });
  const getPageTexts = useCallback(
    async (numbers: number[], isCancelled: () => boolean): Promise<PdfPageText[] | null> => {
      if (!pdf) return null;
      if (pageTextCacheRef.current.pdfUrl !== pdfUrl) {
        pageTextCacheRef.current = { pdfUrl, pages: new Map() };
      }
      const cache = pageTextCacheRef.current.pages;
      const out: PdfPageText[] = [];
      for (const n of numbers) {
        let text = cache.get(n);
        if (!text) {
          const page = await pdf.getPage(n);
          const content = await getRawTextContent(n, page);
          if (isCancelled()) return null;
          text = buildPageText(n, content.items);
          cache.set(n, text);
        }
        out.push(text);
      }
      return out;
    },
    [pdf, pdfUrl, getRawTextContent],
  );

  const handlePageSize = useCallback(
    (pageNumber: number, width: number, height: number) => {
      if (
        Math.abs(width - defaultSize.width) <= 1 &&
        Math.abs(height - defaultSize.height) <= 1
      ) {
        return;
      }
      setPageSizesState((prev) => {
        const base = prev.pdfUrl === pdfUrl ? prev.sizes : {};
        const existing = base[pageNumber];
        if (existing && Math.abs(existing.width - width) <= 1 && Math.abs(existing.height - height) <= 1) {
          return prev;
        }
        return { pdfUrl, sizes: { ...base, [pageNumber]: { width, height } } };
      });
    },
    [pdfUrl, defaultSize.width, defaultSize.height],
  );

  const getRenderPriority = useCallback(
    (pageNumber: number) => Math.abs(pageNumber - currentPageRef.current),
    [],
  );

  // ── 关键词查找 ─────────────────────────────────────────────
  const rootRef = useRef<HTMLDivElement | null>(null);
  const [searchOpen, setSearchOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState<{
    pdfUrl: string;
    query: string;
    matches: PdfMatch[];
    status: SearchStatus;
    current: number;
  }>(() => ({ pdfUrl, query: "", matches: [], status: "idle", current: 0 }));
  const trimmedQuery = query.trim();
  const searchState =
    searchOpen && trimmedQuery && search.pdfUrl === pdfUrl
      ? search
      : { pdfUrl, query: "", matches: NO_MATCHES, status: "idle" as SearchStatus, current: 0 };
  const { matches: searchMatches, current: searchCurrent } = searchState;
  const activeSearchPage = searchMatches[searchCurrent]?.page ?? null;

  useEffect(() => {
    if (!searchOpen || !pdf || !trimmedQuery) return;
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      setSearch((prev) => ({ ...prev, pdfUrl, query: trimmedQuery, status: "searching" }));
      try {
        const all = Array.from({ length: pdf.numPages }, (_, i) => i + 1);
        const pages = await getPageTexts(all, () => cancelled);
        if (cancelled || !pages) return;
        const status: SearchStatus = hasSearchableText(pages) ? "done" : "no_text";
        const matches = status === "done" ? findMatches(pages, trimmedQuery) : [];
        setSearch({ pdfUrl, query: trimmedQuery, matches, status, current: 0 });
        if (matches.length > 0) {
          setCurrentPage(matches[0].page);
          pagesRef.current[matches[0].page]?.scrollIntoView({ block: "center" });
        }
      } catch (err) {
        console.error("PDF search failed:", err);
        if (!cancelled) setSearch({ pdfUrl, query: trimmedQuery, matches: [], status: "done", current: 0 });
      }
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [searchOpen, pdf, pdfUrl, trimmedQuery, setCurrentPage, getPageTexts]);

  // ── 引用定位 ───────────────────────────────────────────────
  const [citeState, setCiteState] = useState<CiteState | null>(null);
  const [citeNoticeHidden, setCiteNoticeHidden] = useState<number | null>(null);
  const cite = citeState && citeState.pdfUrl === pdfUrl ? citeState : null;
  const locateNonce = locate?.nonce;
  const locateRef = useRef(locate);
  const handledRef = useRef(onLocateHandled);
  useEffect(() => {
    locateRef.current = locate;
    handledRef.current = onLocateHandled;
  });

  useEffect(() => {
    const target = locateRef.current;
    if (locateNonce == null || !target || !pdf) return;
    let cancelled = false;
    void (async () => {
      const firstPage = Math.min(pdf.numPages, Math.max(1, target.pages?.[0] ?? 1));
      let next: CiteState;
      if (target.kind === "figure" && target.bbox && target.bbox.length === 4) {
        next = { pdfUrl, target, status: "exact", matches: [], box: { page: firstPage, bbox: target.bbox }, page: firstPage };
      } else {
        const numbers = candidatePages(target.pages, pdf.numPages);
        let matches: PdfMatch[] | null = null;
        try {
          const texts = await getPageTexts(numbers, () => cancelled);
          if (cancelled) return;
          matches = texts ? locateChunk(texts, target.text ?? "") : null;
        } catch (err) {
          console.error("PDF citation locate failed:", err);
        }
        if (cancelled) return;
        next = matches
          ? { pdfUrl, target, status: "exact", matches, box: null, page: matches[0].page }
          : { pdfUrl, target, status: "page", matches: [], box: null, page: firstPage };
      }
      setCiteState(next);
      setCurrentPage(next.page);
      // 懒渲染下目标页可能尚在视口外：无论 exact 还是 page 都先滚到该页，进入视口后由 PdfPageView 精确定位。
      pagesRef.current[next.page]?.scrollIntoView({ block: "start", behavior: "smooth" });
      handledRef.current?.();
    })();
    return () => {
      cancelled = true;
    };
  }, [locateNonce, pdf, pdfUrl, getPageTexts, setCurrentPage]);

  const stepMatch = (delta: number) => {
    const total = searchState.matches.length;
    if (!total) return;
    const next = (searchState.current + delta + total) % total;
    const targetPage = searchState.matches[next].page;
    setSearch({ ...searchState, current: next });
    setCurrentPage(targetPage);
    pagesRef.current[targetPage]?.scrollIntoView({ block: "center" });
  };

  const closeSearch = useCallback(() => {
    setSearchOpen(false);
    setQuery("");
  }, []);

  // Ctrl/Cmd+F：鼠标在阅读器上或焦点在阅读器内时打开查找，不抢别处（如聊天框）的快捷键。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "f") return;
      const root = rootRef.current;
      if (!root || !(root.matches(":hover") || root.contains(document.activeElement))) return;
      e.preventDefault();
      setSearchOpen(true);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const citeMatches = cite?.matches;
  const highlightsByPage = useMemo(() => {
    const byPage = new Map<number, PageHighlight[]>();
    (citeMatches ?? []).forEach((match) => {
      const list = byPage.get(match.page) ?? [];
      list.push({ ranges: match.ranges, current: false, cite: true });
      byPage.set(match.page, list);
    });
    searchMatches.forEach((match, index) => {
      const list = byPage.get(match.page) ?? [];
      list.push({ ranges: match.ranges, current: index === searchCurrent });
      byPage.set(match.page, list);
    });
    return byPage;
  }, [citeMatches, searchMatches, searchCurrent]);

  // 只有引用的起始页带滚动令牌；图框画在图所在页。
  const pageCite = useMemo<PageCite | null>(() => {
    if (!cite || cite.status !== "exact") return null;
    return { token: cite.target.nonce, box: cite.box?.bbox ?? null, scroll: true };
  }, [cite]);
  const showCiteNotice = cite?.status === "page" && citeNoticeHidden !== cite.target.nonce;

  const annotatedPages = useMemo(() => {
    const pages = new Set<number>();
    annotations.forEach((ann) => {
      const page = annotationPage(ann);
      if (page != null) pages.add(page);
    });
    return pages;
  }, [annotations]);

  const viewer = (
    <div
      ref={rootRef}
      style={{
        height: "100%",
        display: "flex",
        flexDirection: "column",
        border: "1px solid var(--border)",
        borderRadius: "var(--radius-lg)",
        overflow: "hidden",
        background: "var(--surface)",
        ...(fullscreen ? { position: "fixed", inset: 0, zIndex: Z.dialog, borderRadius: 0 } : {}),
      }}
    >
      <div
        style={{
          height: 38,
          display: "flex",
          alignItems: "center",
          gap: 8,
          padding: "0 10px",
          borderBottom: "1px solid var(--border)",
          background: "var(--bg-inset)",
        }}
      >
        <span style={{ flex: 1 }} />
        <IconButton
          name="chevL"
          label={t("pdf_prev_page")}
          onClick={() => scrollToPage(currentPage - 1)}
          style={{ opacity: currentPage <= 1 ? 0.45 : 1 }}
        />
        <span style={{ fontSize: 11, color: "var(--fg-muted)", fontFamily: "var(--font-mono)" }}>
          {currentPage}/{pageCount || "-"}
        </span>
        <IconButton
          name="chevR"
          label={t("pdf_next_page")}
          onClick={() => scrollToPage(currentPage + 1)}
          style={{ opacity: pageCount && currentPage >= pageCount ? 0.45 : 1 }}
        />
        <IconButton
          name="zoomOut"
          label={t("pdf_zoom_out")}
          onClick={() => setScale((value) => Math.max(MIN_SCALE, Number((value - SCALE_STEP).toFixed(2))))}
        />
        <span style={{ minWidth: 38, textAlign: "center", fontSize: 11, color: "var(--fg-muted)" }}>
          {Math.round(scale * 100)}%
        </span>
        <IconButton
          name="zoomIn"
          label={t("pdf_zoom_in")}
          onClick={() => setScale((value) => Math.min(MAX_SCALE, Number((value + SCALE_STEP).toFixed(2))))}
        />
        <IconButton name="fitWidth" label={t("pdf_fit_width")} onClick={fitWidth} />
        <IconButton
          name="search"
          label={t("pdf_search")}
          active={searchOpen}
          onClick={() => (searchOpen ? closeSearch() : setSearchOpen(true))}
        />
        <IconButton
          name={fullscreen ? "minimize" : "maximize"}
          label={fullscreen ? t("pdf_exit_fullscreen") : t("pdf_fullscreen")}
          active={fullscreen}
          onClick={() => setFullscreen((value) => !value)}
        />
      </div>

      {showCiteNotice && cite && (
        <div
          role="status"
          style={{
            display: "flex",
            alignItems: "center",
            gap: 8,
            padding: "6px 10px",
            borderBottom: "1px solid var(--border)",
            background: "var(--accent-soft)",
            fontSize: 11.5,
            color: "var(--fg)",
          }}
        >
          <span style={{ flex: 1, minWidth: 0 }}>{t("pdf_cite_page_only", { page: cite.page })}</span>
          {onViewInMd && (
            <button
              type="button"
              onClick={() => onViewInMd(cite.target)}
              style={{
                fontSize: 11,
                fontWeight: 600,
                padding: "3px 9px",
                borderRadius: "var(--radius-sm)",
                border: "1px solid var(--accent-border)",
                background: "var(--surface)",
                color: "var(--accent)",
                cursor: "pointer",
              }}
            >
              {t("pdf_cite_view_in_md")}
            </button>
          )}
          <IconButton name="x" label={t("pdf_cite_dismiss")} onClick={() => setCiteNoticeHidden(cite.target.nonce)} />
        </div>
      )}

      {searchOpen && (
        <PdfSearchBar
          query={query}
          onQueryChange={setQuery}
          total={searchState.matches.length}
          current={searchState.current}
          status={trimmedQuery && searchState.status === "idle" ? "searching" : searchState.status}
          onPrev={() => stepMatch(-1)}
          onNext={() => stepMatch(1)}
          onClose={closeSearch}
        />
      )}

      <div style={{ display: "flex", flex: 1, minHeight: 0, overflow: "hidden" }}>
        <div
          ref={viewportRef}
          onScroll={handleViewportScroll}
          style={{
            flex: 1,
            minHeight: 0,
            overflow: "auto",
            background: "var(--bg)",
            padding: "10px 14px",
          }}
        >
          {loading && <PdfState label="Loading PDF" />}
          {error && <PdfState label={error} tone="error" />}
          {!loading && !error && pdf && (
            <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: 16 }}>
              {Array.from({ length: pageCount }, (_, index) => {
                const pageNumber = index + 1;
                const natural = pageSizes[pageNumber] ?? defaultSize;
                const slotWidth = Math.floor(natural.width * scale);
                const slotHeight = Math.floor(natural.height * scale);
                const active =
                  visiblePages.has(pageNumber) ||
                  Math.abs(pageNumber - currentPage) <= 1 ||
                  cite?.page === pageNumber ||
                  activeSearchPage === pageNumber;
                const flash = cite?.status === "page" && cite.page === pageNumber;
                return (
                  <div
                    key={pageNumber}
                    data-page={pageNumber}
                    ref={(el) => { pagesRef.current[pageNumber] = el; }}
                    style={{
                      position: "relative",
                      width: slotWidth,
                      height: slotHeight,
                      flexShrink: 0,
                      contain: "layout style paint",
                      border: annotatedPages.has(pageNumber)
                        ? "2px solid var(--accent)"
                        : "1px solid var(--border)",
                      boxShadow: "var(--shadow-card)",
                      background: "white",
                    }}
                  >
                    {active && (
                      <PdfPageView
                        pdf={pdf}
                        pageNumber={pageNumber}
                        scale={scale}
                        textLayerCtor={textLayerCtor}
                        highlights={highlightsByPage.get(pageNumber) ?? NO_HIGHLIGHTS}
                        cite={pageCite && cite?.page === pageNumber ? pageCite : null}
                        renderQueue={renderQueue}
                        getPriority={getRenderPriority}
                        getTextContent={getRawTextContent}
                        onPageSize={handlePageSize}
                      />
                    )}
                    {flash && <div key={cite.target.nonce} className={styles.pageFlash} />}
                  </div>
                );
              })}
            </div>
          )}
        </div>
        {annotations.length > 0 && (
          <PdfAnnotationsSidebar annotations={annotations} onJump={scrollToPage} />
        )}
      </div>
    </div>
  );
  // 全屏时挂到 body，避免被面板的 overflow / transform 困住。
  return fullscreen && typeof document !== "undefined" ? createPortal(viewer, document.body) : viewer;
}

const PdfAnnotationsSidebar = React.memo(function PdfAnnotationsSidebar({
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
                borderLeft: `3px solid ${ann.color || "var(--accent)"}`,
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

function PdfState({ label, tone = "neutral" }: { label: string; tone?: "neutral" | "error" }) {
  return (
    <div
      style={{
        minHeight: 260,
        display: "grid",
        placeItems: "center",
        color: tone === "error" ? "var(--danger)" : "var(--fg-subtle)",
        fontSize: 12,
      }}
    >
      {label}
    </div>
  );
}

function annotationPage(annotation: ZoteroAnnotation): number | null {
  if (typeof annotation.page === "number") return annotation.page;
  if (typeof annotation.position?.pageIndex === "number") return annotation.position.pageIndex + 1;
  return null;
}
