"use client";
/**
 * 左栏的集合树：「全部文档」+ Zotero 与本地两组，一棵树、每行含子集合的篇数。
 * 图谱只是行上的状态点（建好 / 正在建 / 中断），没建不画；集合操作收进行尾 ⋯ 菜单（右键同样打开）。
 * 展开的集合与折叠的分组记在本机。键盘：↑↓ 移动，← → 折叠 / 展开，Enter 选中。
 */
import React, { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/ds/Icon";
import { IconButton } from "@/components/ds/IconButton";
import { Popover } from "@/components/ds/Popover";
import type { Collection } from "@/lib/api";
import { useI18n } from "@/lib/i18n";
import { Z } from "@/lib/zLayers";
import styles from "./CollectionTree.module.css";

const cx = (...names: Array<string | false | undefined>) => names.filter(Boolean).join(" ");

export type GraphState = "success" | "building" | "interrupted" | null;

export interface TreeMenuItem {
  key: string;
  icon: string;
  label: string;
  danger?: boolean;
  /** 功能未就绪：画成灰色，点击仍会触发（由调用方提示去哪里配置）。 */
  dimmed?: boolean;
  /** 在这一项之前画分隔线。 */
  separated?: boolean;
  onSelect: () => void;
}

// ─── Row ──────────────────────────────────────────────────────

interface RowProps {
  depth: number;
  label: string;
  active: boolean;
  /** 选中项的祖先。 */
  onPath?: boolean;
  /** 选中项经过的引导线在第几级（-1 = 没有）。 */
  pathGuide?: number;
  /** 键盘焦点从哪一行进入树。 */
  tabStop: boolean;
  count?: number;
  hasKids: boolean;
  open: boolean;
  onToggle: () => void;
  onClick: () => void;
  graph?: GraphState;
  menu?: TreeMenuItem[];
}

function GraphDot({ state }: { state: GraphState }) {
  const { t } = useI18n();
  if (!state) return null;
  const color = state === "success" ? "var(--ok)" : state === "building" ? "var(--info)" : "var(--warn)";
  const title =
    state === "success" ? t("file_graph_built")
    : state === "building" ? t("file_graph_building")
    : t("file_build_interrupted");
  return (
    <span
      title={title}
      style={{
        width: 6,
        height: 6,
        borderRadius: "50%",
        background: color,
        flexShrink: 0,
        animation: state === "building" ? "branchPulse 1.6s ease-in-out infinite" : undefined,
      }}
    />
  );
}

function Row({
  depth, label, active, onPath, pathGuide = -1, tabStop, count, hasKids, open, onToggle, onClick, graph, menu,
}: RowProps) {
  const { t } = useI18n();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLSpanElement>(null);

  function onKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    if (e.target !== e.currentTarget) return; // ⋯ 按钮自己处理
    if (e.key === "Enter" || e.key === " ") onClick();
    else if (e.key === "ArrowRight" && hasKids && !open) onToggle();
    else if (e.key === "ArrowLeft" && hasKids && open) onToggle();
    else if (!moveFocus(e.currentTarget, e.key)) return;
    e.preventDefault();
  }

  return (
    <div
      role="treeitem"
      aria-level={depth + 1}
      aria-selected={active}
      aria-expanded={hasKids ? open : undefined}
      tabIndex={tabStop ? 0 : -1}
      data-depth={depth}
      className={cx(
        styles.row, hasKids && styles.branch, active && styles.active, onPath && styles.onPath,
        onPath && !open && styles.holdsSelection,
      )}
      style={{ ["--depth" as string]: depth }}
      onClick={onClick}
      onKeyDown={onKeyDown}
      onContextMenu={(e) => {
        if (!menu?.length) return;
        e.preventDefault();
        setMenuOpen(true);
      }}
      title={label}
    >
      {Array.from({ length: depth }, (_, at) => (
        <span key={at} aria-hidden className={cx(styles.guide, at === pathGuide && styles.onPath)}
          style={{ ["--at" as string]: at }} />
      ))}
      <span
        className={styles.chevron}
        data-open={open}
        onClick={(e) => {
          if (!hasKids) return;
          e.stopPropagation();
          onToggle();
        }}
      >
        {hasKids && <Icon name="chevR" size={12} />}
      </span>
      <span className={styles.label}>{label}</span>
      <GraphDot state={graph ?? null} />
      <span className={styles.slot}>
        {menu?.length ? (
          <span ref={menuRef} className={cx(styles.menu, menuOpen && styles.open)}>
            <IconButton
              name="dots"
              size={14}
              side="left"
              label={t("file_action_more")}
              active={menuOpen}
              onClick={(e) => { e.stopPropagation(); setMenuOpen((v) => !v); }}
              style={{ width: 24, height: 22, color: active ? "var(--select-fg)" : "var(--fg-muted)", background: "transparent" }}
            />
          </span>
        ) : null}
        {count != null && <span className={cx(styles.count, count === 0 && styles.zero)}>{count}</span>}
      </span>
      {menu?.length ? (
        <Popover
          open={menuOpen}
          anchorRef={menuRef}
          onClose={() => setMenuOpen(false)}
          side="right"
          align="start"
          gap={6}
          zIndex={Z.dropdown}
          style={{
            minWidth: 168,
            padding: 4,
            background: "var(--surface)",
            border: "1px solid var(--border-strong)",
            borderRadius: "var(--radius-md)",
            boxShadow: "var(--shadow-pop)",
          }}
        >
          {/* 浮层经 portal 渲染，React 事件仍会冒泡到行上：拦下，免得点菜单空白处选中集合。 */}
          <div onClick={(e) => e.stopPropagation()} onContextMenu={(e) => e.stopPropagation()}>
          {menu.map((item) => (
            <React.Fragment key={item.key}>
              {item.separated && <div style={{ height: 1, background: "var(--border)", margin: "4px 2px" }} />}
              <MenuRow
                item={item}
                onPick={() => {
                  setMenuOpen(false);
                  item.onSelect();
                }}
              />
            </React.Fragment>
          ))}
          </div>
        </Popover>
      ) : null}
    </div>
  );
}

/** ↑ ↓ Home End 在看得见的行之间移动焦点；← 回到上一级，→ 进入第一个子集合。处理了返回 true。 */
function moveFocus(from: HTMLElement, key: string): boolean {
  const rows = Array.from(from.closest("[role=tree]")?.querySelectorAll<HTMLElement>("[role=treeitem]") ?? []);
  const index = rows.indexOf(from);
  const level = (el: HTMLElement) => Number(el.dataset.depth);
  const target =
    key === "ArrowDown" ? rows[index + 1]
    : key === "ArrowUp" ? rows[index - 1]
    : key === "Home" ? rows[0]
    : key === "End" ? rows[rows.length - 1]
    : key === "ArrowLeft" ? rows.slice(0, index).reverse().find((el) => level(el) < level(from))
    : key === "ArrowRight" ? (rows[index + 1] && level(rows[index + 1]) > level(from) ? rows[index + 1] : undefined)
    : undefined;
  target?.focus();
  target?.scrollIntoView({ block: "nearest" });
  return key.startsWith("Arrow") || key === "Home" || key === "End";
}

function MenuRow({ item, onPick }: { item: TreeMenuItem; onPick: () => void }) {
  const [hover, setHover] = useState(false);
  return (
    <div
      role="menuitem"
      onClick={(e) => { e.stopPropagation(); onPick(); }}
      onMouseEnter={() => setHover(true)}
      onMouseLeave={() => setHover(false)}
      style={{
        display: "flex",
        alignItems: "center",
        gap: 8,
        padding: "6px 10px",
        borderRadius: "var(--radius-sm)",
        cursor: "pointer",
        fontSize: 12.5,
        whiteSpace: "nowrap",
        opacity: item.dimmed ? 0.45 : 1,
        background: hover ? "var(--bg-inset)" : "transparent",
        color: item.danger ? "var(--danger)" : "var(--fg)",
      }}
    >
      <Icon name={item.icon} size={14} style={{ color: item.danger ? "var(--danger)" : "var(--fg-muted)", flexShrink: 0 }} />
      {item.label}
    </div>
  );
}

function Section({ label, open, onToggle, actions, children }: {
  label: string; open: boolean; onToggle: () => void; actions?: React.ReactNode; children: React.ReactNode;
}) {
  return (
    <>
      <div className={styles.section}>
        <button type="button" className={styles.sectionToggle} aria-expanded={open} onClick={onToggle}>
          <span className={styles.chevron} data-open={open}><Icon name="chevR" size={12} /></span>
          {label}
        </button>
        {actions && <div style={{ display: "flex", gap: 1 }}>{actions}</div>}
      </div>
      {open && <div className={styles.sectionBody}>{children}</div>}
    </>
  );
}

const OPEN_KEY = "ka-tree-open";

/** 展开状态：集合默认折叠、分组默认展开，只记与默认不同的。 */
function loadOpen(): Record<string, boolean> {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(OPEN_KEY) ?? "{}");
    return saved && typeof saved === "object" && !Array.isArray(saved) ? saved as Record<string, boolean> : {};
  } catch {
    return {};
  }
}

// ─── Tree ─────────────────────────────────────────────────────

export interface CollectionTreeProps {
  collections: Collection[];
  /** 全库 active 论文数；未取到时为 null（不显示数字）。 */
  libraryTotal: number | null;
  /** 选中键：`z:名字` / `l:名字`；null = 全部文档。 */
  selectedCollection: string | null;
  onSelect: (key: string | null) => void;
  graphStateOf: (collectionName: string) => GraphState;
  menuFor: (c: Collection) => TreeMenuItem[];
  zoteroActions?: React.ReactNode;
  localActions?: React.ReactNode;
  emptyZoteroHint: string;
}

export function CollectionTree({
  collections,
  libraryTotal,
  selectedCollection,
  onSelect,
  graphStateOf,
  menuFor,
  zoteroActions,
  localActions,
  emptyZoteroHint,
}: CollectionTreeProps) {
  const { t } = useI18n();
  const [openKeys, setOpenKeys] = useState<Record<string, boolean>>(loadOpen);
  useEffect(() => {
    try {
      localStorage.setItem(OPEN_KEY, JSON.stringify(openKeys));
    } catch {
      // 本机存储不可用：本次会话内仍然生效。
    }
  }, [openKeys]);

  const childrenByParent = React.useMemo(() => {
    const m: Record<string, Collection[]> = {};
    for (const c of collections) (m[c.parent_key || ""] ||= []).push(c);
    for (const k of Object.keys(m)) m[k].sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    return m;
  }, [collections]);

  const prefixOf = (c: Collection) => (c.origin === "zotero" ? "z:" : "l:");
  const keyOf = (c: Collection) => `${prefixOf(c)}${c.name}`;
  const sectionKey = (c: Collection) => (c.origin === "zotero" ? "section:zotero" : "section:local");
  const sectionOpen = (key: string) => openKeys[key] !== false;
  const toggleSection = (key: string) => setOpenKeys((o) => ({ ...o, [key]: o[key] === false }));

  // 选中的集合（含恢复上次的选择）在折叠的父集合里时，展开它的祖先，让它看得见。
  // 选择或集合列表变了才算一次（渲染期间调整，不放进 effect）。
  const byKey = new Map(collections.map((c) => [c.coll_key ?? "", c]));
  const selected = selectedCollection ? collections.find((c) => keyOf(c) === selectedCollection) : undefined;
  const ancestors: string[] = [];
  for (let p = selected ? byKey.get(selected.parent_key ?? "") : undefined;
    p?.coll_key && !ancestors.includes(p.coll_key); p = byKey.get(p.parent_key ?? "")) {
    ancestors.push(p.coll_key);
  }
  const revealKey = `${selectedCollection ?? ""}|${collections.length}`;
  const [revealed, setRevealed] = useState("");
  if (revealed !== revealKey) {
    setRevealed(revealKey);
    if (ancestors.some((k) => !openKeys[k]) || (selected && !sectionOpen(sectionKey(selected)))) {
      const next = { ...openKeys };
      for (const k of ancestors) next[k] = true;
      if (selected) next[sectionKey(selected)] = true;
      setOpenKeys(next);
    }
  }

  function roots(list: Collection[]): Collection[] {
    const keys = new Set(list.map((c) => c.coll_key || ""));
    return list
      .filter((c) => !c.parent_key || !keys.has(c.parent_key))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  }

  function renderNode(c: Collection, depth: number): React.ReactNode {
    const nodeKey = c.coll_key || keyOf(c);
    const kids = childrenByParent[c.coll_key || ""] ?? [];
    const open = !!openKeys[nodeKey];
    const active = selectedCollection === keyOf(c);
    // 选中项的那条分支（它的同级与祖先之间的引导线）画深一点，往上一眼能找到属于谁。
    const inBranch = !!selected?.parent_key && depth > 0 && c.parent_key === selected.parent_key;
    return (
      <div key={nodeKey}>
        <Row
          depth={depth}
          label={c.name}
          active={active}
          onPath={ancestors.includes(c.coll_key ?? "")}
          pathGuide={inBranch ? depth - 1 : -1}
          tabStop={active}
          count={c.doc_count_total ?? c.doc_count}
          hasKids={kids.length > 0}
          open={open}
          onToggle={() => setOpenKeys((o) => ({ ...o, [nodeKey]: !o[nodeKey] }))}
          onClick={() => {
            onSelect(keyOf(c));
            if (kids.length && !open) setOpenKeys((o) => ({ ...o, [nodeKey]: true }));
          }}
          graph={c.is_system ? null : graphStateOf(c.name)}
          menu={c.is_system ? undefined : menuFor(c)}
        />
        {open && kids.map((ch) => renderNode(ch, depth + 1))}
      </div>
    );
  }

  const zotero = collections.filter((c) => c.origin === "zotero");
  const local = collections.filter((c) => c.origin !== "zotero");

  return (
    <div role="tree" aria-label={t("panel_file")} className={styles.tree}>
      <Row
        depth={0}
        label={t("file_all_documents")}
        active={selectedCollection === null}
        tabStop={!selected}
        count={libraryTotal ?? undefined}
        hasKids={false}
        open={false}
        onToggle={() => {}}
        onClick={() => onSelect(null)}
      />

      <Section label={t("file_section_zotero")} actions={zoteroActions}
        open={sectionOpen("section:zotero")} onToggle={() => toggleSection("section:zotero")}>
        {roots(zotero).map((c) => renderNode(c, 0))}
        {zotero.length === 0 && <div className={styles.hint}>{emptyZoteroHint}</div>}
      </Section>

      <Section label={t("file_section_local")} actions={localActions}
        open={sectionOpen("section:local")} onToggle={() => toggleSection("section:local")}>
        {roots(local).map((c) => renderNode(c, 0))}
      </Section>
    </div>
  );
}
