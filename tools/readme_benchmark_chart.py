"""生成 README「评测结果」的学术风格双语图表（`assets/benchmark-zh.svg` / `-en.svg`）。

数据来源：KA_Benchmark s03 / s04 已完成批次（KA `d91a642`，v3.1.0-preview.1，2026-12-16 核对）。
改数字只改下方数据常量，然后运行：

    python tools/readme_benchmark_chart.py

风格约定（严肃学术 / 技术报告风）：
- 单画布分区排版，用细横线与 A / B / C 分栏标号组织，无嵌套圆角卡片、无营销风 KPI 贴片或胶囊标签。
- 克制配色：中性纸白 / 炭黑底板 + 学术群青蓝主色 + 暖灰基线 + 暗绿纯文本显著差值 + 细虚线外部参照。
- 三大已完成评测套件完整呈现（FRAMES 824 题、MultiHop-RAG 852 题双子图、QASA 917 题双子图），
  页脚以学术图注写明口径与待补项目。
- 静态 SVG，自带亮 / 暗两套高对比主题（`prefers-color-scheme: dark`）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[1] / "assets"

# ── 数据（全部来自 KA_Benchmark 已完成批次，KA d91a642） ────────────────────────

# (mode, old_pct, new_pct, delta_pct, sig, old_cov, new_cov)
FRAMES_ROWS: list[tuple[str, float, float, float, bool, int | None, int | None]] = [
    ("closed_book", 39.7, 38.0, -1.7, False, None, None),
    ("default", 34.5, 34.7, 0.2, False, 65, 65),
    ("enhanced", 59.3, 62.4, 3.0, False, 85, 85),
    ("deep_thinking", 61.8, 74.5, 12.6, True, 89, 91),
]

# (mode, old_score, new_score, delta, sig)
MHR_FA_ROWS: list[tuple[str, float, float, float, bool]] = [
    ("closed_book", 2.68, 2.69, 0.01, False),
    ("default", 3.53, 3.80, 0.27, True),
    ("enhanced", 3.69, 4.06, 0.37, True),
    ("deep_thinking", 3.57, 4.10, 0.53, True),
]

# (mode, old_hits4, new_hits4, delta)
MHR_HITS4_ROWS: list[tuple[str, float, float, float]] = [
    ("default", 0.51, 0.70, 0.19),
    ("enhanced", 0.45, 0.62, 0.17),
    ("deep_thinking", 0.41, 0.80, 0.39),
]

# (mode, cite_f1, cite_prec, cite_rec, evid_hit_pct, rouge_l)
QASA_ROWS: list[tuple[str, float, float, float, float, float]] = [
    ("default", 77.2, 81.8, 73.0, 70.8, 18.3),
    ("enhanced", 69.9, 72.4, 67.7, 77.9, 13.5),
    ("deep_thinking", 70.4, 71.8, 69.1, 79.4, 10.6),
]

# ── 双语文案 ────────────────────────────────────────────────────────────────────

COPY: dict[str, dict[str, Any]] = {
    "zh": {
        "aria": "Knowledge Arch v3.1.0-preview.1 评测结果",
        "title": "Knowledge Arch v3.1.0-preview.1 评测结果",
        "subtitle": (
            "黑盒 HTTP 版本横评 · 回答模型 arc:chat · 盲评模型 arc:nexus（均关思考） · KA d91a642"
        ),
        "leg_prev": "上一轮评测",
        "leg_curr": "v3.1.0-preview.1",
        "leg_ref": "外部论文参照（仅看量级）",
        "frames_head": "FRAMES · 知识类多跳问答",
        "frames_sub": "824 题全量 · 3,338 篇库 · 对照上次评测 KA b37ba0c",
        "frames_col_metric": "准确率 (%)",
        "frames_col_val": "旧 → 新",
        "frames_col_delta": "配对差",
        "frames_col_cov": "金标覆盖",
        "frames_ref_multi": "论文多步 66%",
        "frames_ref_oracle": "Oracle 72.9%",
        "mhr_head": "MultiHop-RAG · 跨文档新闻问答",
        "mhr_sub": "切片 1 · 852 题 · 609 篇新闻 · 对照 v2.1.2 (38446f4)",
        "mhr_fa_col": "事实正确性（1–5 分）",
        "mhr_h4_col": "官方检索 Hits@4（返回 6 / 12 / 18 块）",
        "mhr_ref_paper": "论文最佳 0.66",
        "mhr_evid_note": (
            "证据命中：default 47.1%* · enhanced 57.6%* · "
            "deep_thinking 60.5%*（相对 v2.1.2 均显著提升）"
        ),
        "qasa_head": "QASA (ScholarQABench) · 单篇学术问答",
        "qasa_sub": "新接入 · 已完成 917 / 1,375 题（切片 1–2 · 单篇范围）",
        "qasa_left_col": "引用质量 Cite F1（AutoAIS · 0–100）",
        "qasa_right_col": "证据命中率（% · 单篇检索）",
        "qasa_base_note": (
            "无引用基线 ROUGE-L：closed_book 5.7 · fulltext 13.5"
            "（KA 答长段落、金标中位 25 词，故 ROUGE-L 偏低；单篇范围不可与开放检索论文直比）"
        ),
        "mode": {
            "closed_book": "closed_book",
            "default": "default",
            "enhanced": "enhanced",
            "deep_thinking": "deep_thinking",
        },
        "foot1": (
            "注：* 表示同题配对 bootstrap 95% 置信区间不含 0。"
            "外部参照（FRAMES Gemini-Pro-1.5 / MultiHop-RAG voyage-02）"
            "模型与语料不同，仅作量级参考。"
        ),
        "foot2": (
            "待补：ResearchQA 切片 1 单篇 / 全库（复测中） · QASA 第 3 片（458 题） · "
            "ScholarQA-Multi（108 题，建库中）。LightRAG 两档本轮未评。"
        ),
    },
    "en": {
        "aria": "Knowledge Arch v3.1.0-preview.1 benchmark results",
        "title": "Knowledge Arch v3.1.0-preview.1 — Benchmarks",
        "subtitle": (
            "Black-box HTTP comparison · arc:chat answering · "
            "arc:nexus blind judge (thinking off) · KA d91a642"
        ),
        "leg_prev": "Previous",
        "leg_curr": "v3.1.0-preview.1",
        "leg_ref": "Paper ref (scale only)",
        "frames_head": "FRAMES · Knowledge-Intensive Multi-Hop QA",
        "frames_sub": "824 full questions · 3,338-article library · vs. KA b37ba0c",
        "frames_col_metric": "Accuracy (%)",
        "frames_col_val": "Old → New",
        "frames_col_delta": "Delta",
        "frames_col_cov": "Gold Cov",
        "frames_ref_multi": "Multi-step 66%",
        "frames_ref_oracle": "Oracle 72.9%",
        "mhr_head": "MultiHop-RAG · Cross-Document News QA",
        "mhr_sub": "Slice 1 · 852 questions · 609 articles · vs. v2.1.2 (38446f4)",
        "mhr_fa_col": "Factual Accuracy (1–5)",
        "mhr_h4_col": "Official Hits@4 (6 / 12 / 18 chunks per mode)",
        "mhr_ref_paper": "Paper best 0.66",
        "mhr_evid_note": (
            "Evidence Hit: default 47.1%* · enhanced 57.6%* · deep_thinking 60.5%* "
            "(all significant gains vs. v2.1.2)"
        ),
        "qasa_head": "QASA (ScholarQABench) · Single-Paper Scientific QA",
        "qasa_sub": "Newly added · 917 / 1,375 questions completed (slices 1–2 · single-paper)",
        "qasa_left_col": "Citation Quality · Cite F1 (AutoAIS · 0–100)",
        "qasa_right_col": "Evidence Hit Rate (% · single-paper)",
        "qasa_base_note": (
            "No-citation ROUGE-L baselines: closed_book 5.7 · fulltext 13.5 "
            "(KA writes long paragraphs vs. 25-word median gold; single-paper != open retrieval)"
        ),
        "mode": {
            "closed_book": "closed_book",
            "default": "default",
            "enhanced": "enhanced",
            "deep_thinking": "deep_thinking",
        },
        "foot1": (
            "Note: * denotes paired per-question bootstrap 95% CI excluding 0. "
            "Paper refs (FRAMES Gemini-Pro-1.5 / MultiHop-RAG voyage-02) differ in model & corpus."
        ),
        "foot2": (
            "Pending: ResearchQA slice 1 single-paper & full-library (running) · "
            "QASA slice 3 (458 Qs) · ScholarQA-Multi (108 Qs). LightRAG modes not evaluated."
        ),
    },
}

W = 840
PAD = 28
X_RIGHT = W - PAD  # 812


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt_sign(v: float, fmt: str = ".1f", suffix: str = "") -> str:
    return f"{v:+{fmt}}{suffix}".replace("-", "−")


def bar(x: float, y: float, w: float, h: float, cls: str) -> str:
    """克制平直条形（极微圆角 1px），符合学术出版图表风格。"""
    w = max(w, 1.0)
    return (
        f'<rect class="{cls}" x="{x:.1f}" y="{y:.1f}" '
        f'width="{w:.1f}" height="{h:.1f}" rx="1"/>'
    )


def line(cls: str, x1: float, y1: float, x2: float, y2: float) -> str:
    return (
        f'<line class="{cls}" x1="{x1:.1f}" y1="{y1:.1f}" '
        f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
    )


def panel_header(tag: str, title: str, sub: str, y: float) -> list[str]:
    return [
        f'<text class="panel-tag" x="{PAD}" y="{y:.1f}">{esc(tag)}</text>',
        f'<text class="panel-head" x="{PAD + 20}" y="{y:.1f}">{esc(title)}</text>',
        f'<text class="panel-sub" x="{X_RIGHT}" y="{y:.1f}" text-anchor="end">{esc(sub)}</text>',
    ]


def _header(t: dict[str, Any]) -> tuple[list[str], float]:
    out: list[str] = [
        f'<text class="title" x="{PAD}" y="44">{esc(t["title"])}</text>',
        f'<text class="subtitle" x="{PAD}" y="64">{esc(t["subtitle"])}</text>',
    ]

    # 右上角图例（水平一行，右对齐）
    ly = 41.0
    ref_w = 114 if t["leg_ref"].isascii() else 132
    curr_w = 90
    prev_w = 50 if t["leg_prev"].isascii() else 60

    x_ref_line = X_RIGHT - ref_w - 18
    x_curr_box = x_ref_line - 12 - curr_w - 14
    x_prev_box = x_curr_box - 12 - prev_w - 14

    out.append(
        f'<rect class="bar-prev" x="{x_prev_box:.1f}" y="{ly - 7.5:.1f}" '
        f'width="12" height="7" rx="1"/>'
    )
    out.append(
        f'<text class="legend" x="{x_prev_box + 16:.1f}" y="{ly:.1f}">'
        f'{esc(t["leg_prev"])}</text>'
    )
    out.append(
        f'<rect class="bar-curr" x="{x_curr_box:.1f}" y="{ly - 7.5:.1f}" '
        f'width="12" height="7" rx="1"/>'
    )
    out.append(
        f'<text class="legend" x="{x_curr_box + 16:.1f}" y="{ly:.1f}">'
        f'{esc(t["leg_curr"])}</text>'
    )
    out.append(line("ref-line", x_ref_line, ly - 4, x_ref_line + 14, ly - 4))
    out.append(
        f'<text class="legend" x="{x_ref_line + 18:.1f}" y="{ly:.1f}">'
        f'{esc(t["leg_ref"])}</text>'
    )
    out.append(line("rule-heavy", PAD, 78, X_RIGHT, 78))
    return out, 102.0


def _panel_frames(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("A", t["frames_head"], t["frames_sub"], y0)

    label_x = PAD + 110       # 138
    x0 = PAD + 122            # 150 (0%)
    x1 = PAD + 536            # 564 (100%), width = 414
    col_val_x = PAD + 646     # 674 (right-aligned old->new)
    col_delta_x = PAD + 716   # 744 (right-aligned delta)
    col_cov_x = X_RIGHT       # 812 (right-aligned cov)

    def sx(pct: float) -> float:
        return x0 + (pct / 100.0) * (x1 - x0)

    hdr_y = y0 + 26.0
    plot_top = y0 + 34.0
    row_h = 30.0
    plot_bot = plot_top + row_h * len(FRAMES_ROWS)

    out.append(
        f'<text class="col-head" x="{x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["frames_col_metric"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{col_val_x:.1f}" y="{hdr_y:.1f}" '
        f'text-anchor="end">{esc(t["frames_col_val"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{col_delta_x:.1f}" y="{hdr_y:.1f}" '
        f'text-anchor="end">{esc(t["frames_col_delta"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{col_cov_x:.1f}" y="{hdr_y:.1f}" '
        f'text-anchor="end">{esc(t["frames_col_cov"])}</text>'
    )

    for tick in (0, 25, 50, 75, 100):
        tx = sx(tick)
        out.append(line("axis" if tick == 0 else "grid", tx, plot_top, tx, plot_bot))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{plot_bot + 14:.1f}" '
            f'text-anchor="middle">{tick}%</text>'
        )

    rx_multi = sx(66.0)
    rx_oracle = sx(72.9)
    out.append(line("ref-line", rx_multi, plot_top - 2, rx_multi, plot_bot))
    out.append(
        f'<text class="ref-lbl" x="{rx_multi - 5:.1f}" y="{hdr_y:.1f}" '
        f'text-anchor="end">{esc(t["frames_ref_multi"])}</text>'
    )
    out.append(line("ref-line", rx_oracle, plot_top - 2, rx_oracle, plot_bot))
    out.append(
        f'<text class="ref-lbl" x="{rx_oracle + 5:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["frames_ref_oracle"])}</text>'
    )

    for idx, (mode, old_v, new_v, delta, sig, old_cov, new_cov) in enumerate(FRAMES_ROWS):
        ry = plot_top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(line("row-sep", PAD, ry, X_RIGHT, ry))

        lbl_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{label_x}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )

        out.append(bar(x0, ry + 5.5, sx(old_v) - x0, 6.0, "bar-prev"))
        if mode == "closed_book":
            curr_cls = "bar-base"
        elif mode == "deep_thinking":
            curr_cls = "bar-hero"
        else:
            curr_cls = "bar-curr"
        out.append(bar(x0, ry + 13.5, sx(new_v) - x0, 10.5, curr_cls))

        val_cls = "val-strong" if sig else "val"
        out.append(
            f'<text x="{col_val_x:.1f}" y="{cy + 4:.1f}" text-anchor="end">'
            f'<tspan class="val-old">{old_v:.1f}</tspan>'
            f'<tspan class="arrow"> → </tspan>'
            f'<tspan class="{val_cls}">{new_v:.1f}%</tspan></text>'
        )

        d_txt = fmt_sign(delta, ".1f", "%") + ("*" if sig else "")
        d_cls = "delta-pos" if sig else "delta-muted"
        out.append(
            f'<text class="{d_cls}" x="{col_delta_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(d_txt)}</text>'
        )

        if old_cov is None or new_cov is None:
            out.append(
                f'<text class="muted" x="{col_cov_x:.1f}" y="{cy + 4:.1f}" '
                f'text-anchor="end">—</text>'
            )
        elif old_cov == new_cov:
            out.append(
                f'<text class="muted" x="{col_cov_x:.1f}" y="{cy + 4:.1f}" '
                f'text-anchor="end">{new_cov}%</text>'
            )
        else:
            out.append(
                f'<text class="val-strong" x="{col_cov_x:.1f}" y="{cy + 4:.1f}" '
                f'text-anchor="end">{old_cov}→{new_cov}%</text>'
            )

    sep_y = plot_bot + 30.0
    out.append(line("rule", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 26.0


def _panel_multihop(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("B", t["mhr_head"], t["mhr_sub"], y0)

    mid_x = W / 2.0  # 420
    hdr_y = y0 + 26.0
    top = y0 + 36.0
    row_h = 30.0

    # ── 左半：事实正确性 (1–5) ──
    l_lbl_x = PAD + 94       # 122
    l_x0 = PAD + 104         # 132
    l_x1 = PAD + 242         # 270 (width 138)
    l_val_x = PAD + 328      # 356 (right-aligned)
    l_del_x = mid_x - 14     # 406 (right-aligned, 50px gap for +0.53*)

    def lsx(score: float) -> float:
        return l_x0 + (score - 1.0) / 4.0 * (l_x1 - l_x0)

    l_bot = top + row_h * len(MHR_FA_ROWS)
    out.append(
        f'<text class="col-head" x="{l_x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["mhr_fa_col"])}</text>'
    )
    for v in (1, 2, 3, 4, 5):
        tx = lsx(v)
        out.append(line("axis" if v == 1 else "grid", tx, top, tx, l_bot))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{l_bot + 14:.1f}" '
            f'text-anchor="middle">{v}</text>'
        )

    for idx, (mode, old_s, new_s, delta, sig) in enumerate(MHR_FA_ROWS):
        ry = top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(line("row-sep", PAD, ry, mid_x - 16, ry))
        lbl_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{l_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        out.append(bar(l_x0, ry + 5.5, lsx(old_s) - l_x0, 6.0, "bar-prev"))
        if mode == "closed_book":
            curr_cls = "bar-base"
        elif mode == "deep_thinking":
            curr_cls = "bar-hero"
        else:
            curr_cls = "bar-curr"
        out.append(bar(l_x0, ry + 13.5, lsx(new_s) - l_x0, 10.5, curr_cls))

        val_cls = "val-strong" if sig else "val"
        out.append(
            f'<text x="{l_val_x:.1f}" y="{cy + 4:.1f}" text-anchor="end">'
            f'<tspan class="val-old">{old_s:.2f}</tspan>'
            f'<tspan class="arrow">→</tspan>'
            f'<tspan class="{val_cls}">{new_s:.2f}</tspan></text>'
        )
        d_txt = fmt_sign(delta, ".2f") + ("*" if sig else "")
        d_cls = "delta-pos" if sig else "delta-muted"
        out.append(
            f'<text class="{d_cls}" x="{l_del_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(d_txt)}</text>'
        )

    # 中间分隔竖线
    out.append(line("rule", mid_x, hdr_y - 10, mid_x, l_bot + 16))

    # ── 右半：官方 Hits@4 (0–1) ──
    rx_base = mid_x + 16     # 436
    r_lbl_x = rx_base + 92   # 528
    r_x0 = rx_base + 102     # 538
    r_x1 = rx_base + 240     # 676 (width 138)
    r_val_x = rx_base + 328  # 764 (right-aligned)
    r_del_x = X_RIGHT        # 812 (right-aligned, 48px gap for +0.39)

    def rsx(v: float) -> float:
        return r_x0 + v * (r_x1 - r_x0)

    r_top = top + 16.0
    r_row_h = 31.0
    r_bot = r_top + r_row_h * len(MHR_HITS4_ROWS)

    out.append(
        f'<text class="col-head" x="{r_x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["mhr_h4_col"])}</text>'
    )
    for v in (0.0, 0.25, 0.5, 0.75, 1.0):
        tx = rsx(v)
        out.append(line("axis" if v == 0.0 else "grid", tx, r_top, tx, r_bot))
        lbl = "0" if v == 0 else ("1" if v == 1 else f"{v:.2f}".rstrip("0"))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{r_bot + 14:.1f}" '
            f'text-anchor="middle">{lbl}</text>'
        )

    ref_x = rsx(0.66)
    out.append(line("ref-line", ref_x, r_top - 3, ref_x, r_bot))
    out.append(
        f'<text class="ref-lbl" x="{ref_x:.1f}" y="{r_top - 6:.1f}" '
        f'text-anchor="middle">{esc(t["mhr_ref_paper"])}</text>'
    )

    for idx, (mode, old_h, new_h, delta) in enumerate(MHR_HITS4_ROWS):
        ry = r_top + idx * r_row_h
        cy = ry + r_row_h / 2
        if idx > 0:
            out.append(line("row-sep", rx_base, ry, X_RIGHT, ry))
        lbl_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{r_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        out.append(bar(r_x0, ry + 6.0, rsx(old_h) - r_x0, 6.0, "bar-prev"))
        curr_cls = "bar-hero" if mode == "deep_thinking" else "bar-curr"
        out.append(bar(r_x0, ry + 14.0, rsx(new_h) - r_x0, 10.5, curr_cls))

        out.append(
            f'<text x="{r_val_x:.1f}" y="{cy + 4:.1f}" text-anchor="end">'
            f'<tspan class="val-old">{old_h:.2f}</tspan>'
            f'<tspan class="arrow">→</tspan>'
            f'<tspan class="val-strong">{new_h:.2f}</tspan></text>'
        )
        out.append(
            f'<text class="delta-pos" x="{r_del_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(fmt_sign(delta, ".2f"))}</text>'
        )

    note_y = max(l_bot, r_bot) + 33.0
    out.append(
        f'<text class="sub-foot" x="{PAD}" y="{note_y:.1f}">'
        f'{esc(t["mhr_evid_note"])}</text>'
    )
    sep_y = note_y + 14.0
    out.append(line("rule", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 26.0


def _panel_qasa(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("C", t["qasa_head"], t["qasa_sub"], y0)

    mid_x = W / 2.0  # 420
    hdr_y = y0 + 26.0
    top = y0 + 35.0
    row_h = 28.0
    bot = top + row_h * len(QASA_ROWS)

    # 左半：Cite F1 (0–100)
    l_lbl_x = PAD + 94       # 122
    l_x0 = PAD + 104         # 132
    l_x1 = PAD + 258         # 286 (width 154)
    l_val_x = PAD + 268      # 296

    # 右半：Evidence Hit (0–100%)
    rx_base = mid_x + 16     # 436
    r_lbl_x = rx_base + 92   # 528
    r_x0 = rx_base + 102     # 538
    r_x1 = rx_base + 256     # 692 (width 154)
    r_val_x = rx_base + 266  # 702

    out.append(
        f'<text class="col-head" x="{l_x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["qasa_left_col"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{r_x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["qasa_right_col"])}</text>'
    )
    out.append(line("rule", mid_x, hdr_y - 10, mid_x, bot + 16))

    for tick in (0, 25, 50, 75, 100):
        lx_t = l_x0 + (tick / 100.0) * (l_x1 - l_x0)
        rx_t = r_x0 + (tick / 100.0) * (r_x1 - r_x0)
        cls = "axis" if tick == 0 else "grid"
        out.append(line(cls, lx_t, top, lx_t, bot))
        out.append(
            f'<text class="tick" x="{lx_t:.1f}" y="{bot + 14:.1f}" '
            f'text-anchor="middle">{tick}</text>'
        )
        out.append(line(cls, rx_t, top, rx_t, bot))
        out.append(
            f'<text class="tick" x="{rx_t:.1f}" y="{bot + 14:.1f}" '
            f'text-anchor="middle">{tick}%</text>'
        )

    for idx, (mode, cf1, cprec, crec, ehit, rouge) in enumerate(QASA_ROWS):
        ry = top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(line("row-sep", PAD, ry, mid_x - 16, ry))
            out.append(line("row-sep", rx_base, ry, X_RIGHT, ry))

        # 左半：Cite F1
        l_mcls = "mode-strong" if mode == "default" else "mode"
        out.append(
            f'<text class="{l_mcls}" x="{l_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        lw = (cf1 / 100.0) * (l_x1 - l_x0)
        out.append(bar(l_x0, cy - 5.5, lw, 11.0, "bar-hero" if mode == "default" else "bar-curr"))
        l_vcls = "val-strong" if mode == "default" else "val"
        out.append(
            f'<text x="{l_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="{l_vcls}">{cf1:.1f}</tspan>'
            f'<tspan class="muted-sm" dx="6">P {cprec:.1f} / R {crec:.1f}</tspan></text>'
        )

        # 右半：Evidence Hit
        r_mcls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{r_mcls}" x="{r_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        rw = (ehit / 100.0) * (r_x1 - r_x0)
        r_bcls = "bar-sec-hero" if mode == "deep_thinking" else "bar-sec"
        out.append(bar(r_x0, cy - 5.5, rw, 11.0, r_bcls))
        r_vcls = "val-strong" if mode == "deep_thinking" else "val"
        out.append(
            f'<text x="{r_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="{r_vcls}">{ehit:.1f}%</tspan>'
            f'<tspan class="muted-sm" dx="6">ROUGE-L {rouge:.1f}</tspan></text>'
        )

    note_y = bot + 32.0
    out.append(
        f'<text class="sub-foot" x="{PAD}" y="{note_y:.1f}">{esc(t["qasa_base_note"])}</text>'
    )
    sep_y = note_y + 14.0
    out.append(line("rule-heavy", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 20.0


def _footer(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = [
        f'<text class="foot" x="{PAD}" y="{y0:.1f}">{esc(t["foot1"])}</text>',
        f'<text class="foot" x="{PAD}" y="{y0 + 17:.1f}">{esc(t["foot2"])}</text>',
    ]
    return out, y0 + 38.0


def render(lang: str) -> str:
    t = COPY[lang]
    parts: list[str] = []

    p, y = _header(t)
    parts.extend(p)
    p, y = _panel_frames(t, y)
    parts.extend(p)
    p, y = _panel_multihop(t, y)
    parts.extend(p)
    p, y = _panel_qasa(t, y)
    parts.extend(p)
    p, h = _footer(t, y)
    parts.extend(p)

    style = """
  text {
    font-family: system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei",
                 "Noto Sans CJK SC", sans-serif;
    font-variant-numeric: tabular-nums;
    fill: #27272a;
  }
  .bg { fill: #fcfcfb; stroke: #deded9; stroke-width: 1; }
  .title { font-size: 16.5px; font-weight: 700; fill: #111110; letter-spacing: -0.2px; }
  .subtitle { font-size: 11px; fill: #63625e; }
  .legend { font-size: 10.5px; fill: #4a4946; }
  .rule-heavy { stroke: #c8c7c1; stroke-width: 1; }
  .rule { stroke: #e6e5e0; stroke-width: 1; }
  .panel-tag { font-size: 13.5px; font-weight: 700; fill: #111110; }
  .panel-head { font-size: 13px; font-weight: 600; fill: #181817; }
  .panel-sub { font-size: 10.5px; fill: #6f6e69; }
  .col-head { font-size: 10.5px; font-weight: 600; fill: #575652; }
  .mode { font-size: 11px; fill: #4a4946; }
  .mode-strong { font-size: 11px; font-weight: 700; fill: #111110; }
  .val { font-size: 11px; font-weight: 500; fill: #1f1f1d; }
  .val-strong { font-size: 11px; font-weight: 700; fill: #111110; }
  .val-old { font-size: 10.5px; fill: #8c8b85; }
  .arrow { font-size: 10px; fill: #a1a09a; }
  .delta-pos { font-size: 11px; font-weight: 700; fill: #1b5e3c; }
  .delta-muted { font-size: 10.5px; fill: #7a7974; }
  .muted { font-size: 10.5px; fill: #6f6e69; }
  .muted-sm { font-size: 10px; fill: #73726d; }
  .tick { font-size: 10px; fill: #8c8b85; }
  .sub-foot { font-size: 10.5px; fill: #63625e; }
  .foot { font-size: 10.5px; fill: #6f6e69; }
  .bar-prev { fill: #d4d3cd; }
  .bar-base { fill: #7d7c76; }
  .bar-curr { fill: #2c5f8a; }
  .bar-hero { fill: #183e63; }
  .bar-sec { fill: #55738c; }
  .bar-sec-hero { fill: #334e68; }
  .grid { stroke: #ecebe6; stroke-width: 1; }
  .axis { stroke: #b8b7b0; stroke-width: 1; }
  .row-sep { stroke: #f2f1ec; stroke-width: 1; }
  .ref-line { stroke: #9a5b3c; stroke-width: 1.1; stroke-dasharray: 3 3; }
  .ref-lbl { font-size: 10px; font-weight: 600; fill: #8c4f32; }
  @media (prefers-color-scheme: dark) {
    text { fill: #d4d4cf; }
    .bg { fill: #161615; stroke: #2c2c29; }
    .title, .panel-tag, .panel-head, .mode-strong, .val-strong { fill: #f2f1ec; }
    .subtitle, .panel-sub, .col-head, .muted, .muted-sm,
    .sub-foot, .foot, .delta-muted { fill: #91908a; }
    .legend, .mode { fill: #c2c1ba; }
    .val { fill: #e2e1dc; }
    .val-old, .arrow, .tick { fill: #6e6d68; }
    .delta-pos { fill: #6bc497; }
    .rule-heavy { stroke: #3a3a36; }
    .rule { stroke: #272724; }
    .bar-prev { fill: #3b3b37; }
    .bar-base { fill: #6e6d67; }
    .bar-curr { fill: #4f86b8; }
    .bar-hero { fill: #78aee0; }
    .bar-sec { fill: #6c8aa3; }
    .bar-sec-hero { fill: #95b5cf; }
    .grid { stroke: #222220; }
    .axis { stroke: #474742; }
    .row-sep { stroke: #1e1e1c; }
    .ref-line { stroke: #c48866; }
    .ref-lbl { fill: #d49b7a; }
  }"""

    h_int = int(round(h))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h_int}" '
        f'viewBox="0 0 {W} {h_int}" role="img" aria-label="{esc(t["aria"])}">\n'
        f"<title>{esc(t['aria'])}</title>\n"
        f"<style>{style}\n</style>\n"
        f'<rect class="bg" x="0.5" y="0.5" width="{W - 1}" height="{h_int - 1}" rx="6"/>\n'
        + "\n".join(parts)
        + "\n</svg>\n"
    )


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for lang in ("zh", "en"):
        path = OUT / f"benchmark-{lang}.svg"
        path.write_text(render(lang), encoding="utf-8")
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
