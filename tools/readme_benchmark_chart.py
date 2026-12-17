"""生成 README「评测结果」的学术风格双语图表（`assets/benchmark-zh.svg` / `-en.svg`）。

数据来源：KA_Benchmark s03 / s04 最终汇总（`summary_s03_s04.json`，KA `d91a642`，含 P36–P51）。
改数字只改下方数据常量，然后运行：

    python tools/readme_benchmark_chart.py

风格约定（严肃学术 / 技术报告风）：
- 单画布分区排版，用细横线与 A / B / C / D / E 分栏标号组织，无嵌套圆角卡片、无营销风 KPI 贴片。
- 克制配色：中性纸白 / 炭黑底板 + 学术群青蓝主色 + 暖灰基线 + 暗绿纯文本显著差值 + 细虚线外部参照。
- 完整呈现五大评测模块（ResearchQA 单篇/全库、MultiHop-RAG、FRAMES、幻觉率、ScholarQABench）。
- 静态 SVG，自带亮 / 暗两套高对比主题（`prefers-color-scheme: dark`）。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[1] / "assets"

# ── 数据（全部来自 KA_Benchmark summary_s03_s04.json，KA d91a642） ──────────────

# ResearchQA 切片 1（1,036 题，对照 v2.1.2 38446f4）：(mode, old_fa, new_fa, delta, sig)
RQA_PAPER_FA: list[tuple[str, float, float, float, bool]] = [
    ("closed_book", 2.33, 2.37, 0.04, False),
    ("default", 4.66, 4.77, 0.11, True),
    ("enhanced", 4.65, 4.80, 0.15, True),
    ("deep_thinking", 4.61, 4.80, 0.19, True),
    ("fulltext", 4.87, 4.91, 0.03, True),
]

RQA_LIB_FA: list[tuple[str, float, float, float, bool]] = [
    ("default", 4.21, 4.62, 0.41, True),
    ("enhanced", 4.34, 4.58, 0.25, True),
    ("deep_thinking", 4.25, 4.54, 0.28, True),
]

# MultiHop-RAG 切片 1（852 题，609 篇，对照 v2.1.2 38446f4）
MHR_FA_ROWS: list[tuple[str, float, float, float, bool]] = [
    ("closed_book", 2.68, 2.69, 0.01, False),
    ("default", 3.53, 3.80, 0.27, True),
    ("enhanced", 3.69, 4.06, 0.37, True),
    ("deep_thinking", 3.57, 4.10, 0.53, True),
]

MHR_HITS4_ROWS: list[tuple[str, float, float, float]] = [
    ("default", 0.51, 0.70, 0.19),
    ("enhanced", 0.45, 0.62, 0.17),
    ("deep_thinking", 0.41, 0.80, 0.39),
]

# FRAMES 全量（824 题，3,338 篇，对照 b37ba0c）
# (mode, old_pct, new_pct, delta_pct, sig, old_cov, new_cov, cov_sig)
FRAMES_ROWS: list[tuple[str, float, float, float, bool, int | None, int | None, bool]] = [
    ("closed_book", 39.7, 38.0, -1.7, False, None, None, False),
    ("default", 34.5, 34.7, 0.2, False, 65, 65, False),
    ("enhanced", 59.3, 62.4, 3.0, False, 85, 85, False),
    ("deep_thinking", 61.8, 74.5, 12.6, True, 89, 91, True),
]

# 幻觉率（越低越好）：(dataset_key, old_pct, new_pct, delta_pct, sig)
HALLUC_ENHANCED: list[tuple[str, float, float, float, bool]] = [
    ("frames", 19.4, 9.1, -10.3, True),
    ("mhr", 30.5, 22.5, -8.0, True),
    ("rqa_paper", 4.9, 3.0, -1.9, True),
    ("rqa_lib", 10.4, 6.6, -3.8, True),
]

HALLUC_DEEP: list[tuple[str, float, float, float, bool]] = [
    ("frames", 12.5, 8.6, -3.9, True),
    ("mhr", 32.8, 22.3, -10.5, True),
    ("rqa_paper", 7.1, 2.4, -4.7, True),
    ("rqa_lib", 8.9, 5.8, -3.1, True),
]

# ScholarQABench（新接入，全量，无旧版对照）
# QASA (1,375 题): (mode, cite_f1, evid_hit_pct, rouge_l)
QASA_ROWS: list[tuple[str, float, float, float]] = [
    ("default", 77.6, 70.8, 18.1),
    ("enhanced", 69.2, 78.0, 13.5),
    ("deep_thinking", 70.4, 79.3, 10.8),
]

# Multi (108 题): (mode, cite_f1, expert_paper_pct, prometheus)
MULTI_ROWS: list[tuple[str, float, int, float]] = [
    ("default", 75.0, 43, 3.99),
    ("enhanced", 60.4, 57, 4.28),
    ("deep_thinking", 59.8, 64, 4.69),
]

# ── 双语文案 ────────────────────────────────────────────────────────────────────

COPY: dict[str, dict[str, Any]] = {
    "zh": {
        "aria": "Knowledge Arch (d91a642) 评测结果总览",
        "title": "Knowledge Arch 评测结果（KA d91a642）",
        "subtitle": (
            "黑盒 HTTP 版本横评 · 回答 arc:chat · 评审 arc:nexus（均关思考） · 含 P36–P51"
        ),
        "leg_prev": "上一轮",
        "leg_curr": "d91a642",
        "leg_ref": "论文参照（仅看量级）",
        "rqa_head": "ResearchQA · 论文问答",
        "rqa_sub": "切片 1 · 1,036 题 · 对照 v2.1.2 (38446f4)",
        "rqa_left_col": "单篇范围 · 事实正确性（1–5）",
        "rqa_right_col": "全库范围（494 篇 / 约 5.2 万块）· 事实正确性",
        "rqa_note": (
            "全库证据命中：default 84.5%*（找对论文 95.8%*） · "
            "enhanced 82.2%*（94.8%*） · deep_thinking 78.4%*（94.6%）"
        ),
        "mhr_head": "MultiHop-RAG · 跨文档新闻问答",
        "mhr_sub": "切片 1 · 852 题 · 609 篇 · 对照 v2.1.2 (38446f4)",
        "mhr_fa_col": "事实正确性（1–5）",
        "mhr_h4_col": "官方 Hits@4（各档返回块数不同）",
        "mhr_ref_paper": "论文最佳 0.66",
        "mhr_evid_note": (
            "证据命中：default 47.1%* · enhanced 57.6%* · "
            "deep_thinking 60.5%*（相对 v2.1.2 均显著提升）"
        ),
        "frames_head": "FRAMES · 知识类多跳问答",
        "frames_sub": "824 题全量 · 3,338 篇维基 · 对照 KA b37ba0c",
        "frames_col_metric": "准确率 (%)",
        "frames_col_val": "旧 → 新",
        "frames_col_delta": "配对差",
        "frames_col_cov": "金标覆盖",
        "frames_ref_multi": "论文多步 66%",
        "frames_ref_oracle": "Oracle 72.9%",
        "halluc_head": "幻觉率 · 给了实质答案但答错（拒答不算，越低越好）",
        "halluc_sub": "同题配对对照上一轮",
        "halluc_left_col": "enhanced（%）",
        "halluc_right_col": "deep_thinking（%）",
        "halluc_note": (
            "default：FRAMES 9.6% · MultiHop-RAG 23.9% · ResearchQA 单篇 4.0% / 全库 6.3%*；"
            "closed_book 均在 50.7%–56.4%"
        ),
        "sqa_head": "ScholarQABench · 学术引用问答（新接入，无旧版对照）",
        "sqa_sub": "QASA 1,375 题全量 · Multi 108 题全量",
        "sqa_left_col": "QASA · 引用 F1（AutoAIS · 0–100）",
        "sqa_right_col": "Multi · 引用 F1（AutoAIS · 0–100）",
        "sqa_qasa_ann": "命中 {hit:.1f}% · R-L {rl:.1f}",
        "sqa_multi_ann": "找对论文 {ep}% · Prom {pr:.2f}",
        "sqa_note": (
            "取舍：高档位找到更多证据与专家引用论文、写得更全，引用更松；default 引用最准。"
            "closed_book：QASA R-L 5.7 · Multi Prom 4.44"
        ),
        "ds": {
            "frames": "FRAMES",
            "mhr": "MultiHop-RAG",
            "rqa_paper": "ResearchQA 单篇",
            "rqa_lib": "ResearchQA 全库",
        },
        "foot1": (
            "注：* 表示同题配对 bootstrap 95% 置信区间不含 0。"
            "ResearchQA / MultiHop-RAG 为切片 1（1/6、1/3 分层抽样）；FRAMES / QASA / Multi 全量。"
        ),
        "foot2": (
            "外部参照模型与语料不同，仅看量级。FRAMES deep_thinking 有 1 题因上游故障不计入；"
            "LightRAG 两档本轮未评。"
        ),
    },
    "en": {
        "aria": "Knowledge Arch (d91a642) benchmark results overview",
        "title": "Knowledge Arch Benchmarks (KA d91a642)",
        "subtitle": (
            "Black-box HTTP comparison · arc:chat answering · "
            "arc:nexus judge (thinking off) · P36–P51"
        ),
        "leg_prev": "Previous",
        "leg_curr": "d91a642",
        "leg_ref": "Paper ref (scale only)",
        "rqa_head": "ResearchQA · Scientific Paper QA",
        "rqa_sub": "Slice 1 · 1,036 Qs · vs. v2.1.2 (38446f4)",
        "rqa_left_col": "Single-Paper · Factual Accuracy (1–5)",
        "rqa_right_col": "Full-Library (494 papers / ~52k chunks) · Accuracy",
        "rqa_note": (
            "Full-library evidence hit: default 84.5%* (paper 95.8%*) · "
            "enhanced 82.2%* (94.8%*) · deep_thinking 78.4%* (94.6%)"
        ),
        "mhr_head": "MultiHop-RAG · Cross-Document News QA",
        "mhr_sub": "Slice 1 · 852 Qs · 609 articles · vs. v2.1.2 (38446f4)",
        "mhr_fa_col": "Factual Accuracy (1–5)",
        "mhr_h4_col": "Official Hits@4 (chunk count varies by mode)",
        "mhr_ref_paper": "Paper best 0.66",
        "mhr_evid_note": (
            "Evidence hit: default 47.1%* · enhanced 57.6%* · deep_thinking 60.5%* "
            "(all significant gains vs. v2.1.2)"
        ),
        "frames_head": "FRAMES · Knowledge-Intensive Multi-Hop QA",
        "frames_sub": "824 full Qs · 3,338 Wikipedia articles · vs. KA b37ba0c",
        "frames_col_metric": "Accuracy (%)",
        "frames_col_val": "Old → New",
        "frames_col_delta": "Delta",
        "frames_col_cov": "Gold Cov",
        "frames_ref_multi": "Multi-step 66%",
        "frames_ref_oracle": "Oracle 72.9%",
        "halluc_head": "Hallucination Rate · Wrong Substantive Answers (lower is better)",
        "halluc_sub": "Abstentions excluded · paired vs. previous",
        "halluc_left_col": "enhanced (%)",
        "halluc_right_col": "deep_thinking (%)",
        "halluc_note": (
            "default: FRAMES 9.6% · MultiHop-RAG 23.9% · ResearchQA paper 4.0% / library 6.3%*; "
            "closed_book 50.7%–56.4%"
        ),
        "sqa_head": "ScholarQABench · Scientific Citation QA (newly added, no prior baseline)",
        "sqa_sub": "QASA 1,375 full Qs · Multi 108 full Qs",
        "sqa_left_col": "QASA · Cite F1 (AutoAIS · 0–100)",
        "sqa_right_col": "Multi · Cite F1 (AutoAIS · 0–100)",
        "sqa_qasa_ann": "Hit {hit:.1f}% · R-L {rl:.1f}",
        "sqa_multi_ann": "Paper {ep}% · Prom {pr:.2f}",
        "sqa_note": (
            "Trade-off: higher modes retrieve more evidence & expert papers with looser citations; "
            "default cites most tightly. closed_book: QASA R-L 5.7 · Multi Prom 4.44"
        ),
        "ds": {
            "frames": "FRAMES",
            "mhr": "MultiHop-RAG",
            "rqa_paper": "ResearchQA Paper",
            "rqa_lib": "ResearchQA Lib",
        },
        "foot1": (
            "Note: * marks paired per-question bootstrap 95% CI excluding 0. "
            "ResearchQA / MultiHop-RAG use slice 1 (1/6, 1/3); FRAMES / QASA / Multi are full."
        ),
        "foot2": (
            "Paper refs differ in model & corpus (scale only). "
            "1 FRAMES deep_thinking Q excluded (upstream outage); LightRAG modes not evaluated."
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

    ly = 41.0
    ref_w = 114 if t["leg_ref"].isascii() else 112
    curr_w = 56
    prev_w = 50 if t["leg_prev"].isascii() else 42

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
    return out, 100.0


def _draw_score_subpanel(
    rows: list[tuple[str, float, float, float, bool]],
    x_base: float,
    x_right: float,
    top: float,
    hdr_y: float,
    col_head: str,
    hero_mode: str,
    row_h: float = 27.0,
) -> tuple[list[str], float]:
    """绘制 1–5 分制双条对照子图（旧 → 新 + 配对差）。"""
    out: list[str] = []
    lbl_x = x_base + 92
    x0 = x_base + 102
    x1 = x_right - 134
    val_x = x_right - 54
    del_x = x_right

    def sx(score: float) -> float:
        return x0 + (score - 1.0) / 4.0 * (x1 - x0)

    bot = top + row_h * len(rows)
    out.append(f'<text class="col-head" x="{x0:.1f}" y="{hdr_y:.1f}">{esc(col_head)}</text>')
    for v in (1, 2, 3, 4, 5):
        tx = sx(v)
        out.append(line("axis" if v == 1 else "grid", tx, top, tx, bot))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{bot + 13:.1f}" text-anchor="middle">{v}</text>'
        )

    for idx, (mode, old_s, new_s, delta, sig) in enumerate(rows):
        ry = top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(line("row-sep", x_base, ry, x_right, ry))

        lbl_cls = "mode-strong" if mode == hero_mode else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(mode)}</text>'
        )
        out.append(bar(x0, ry + 4.5, sx(old_s) - x0, 5.5, "bar-prev"))
        if mode in ("closed_book", "fulltext"):
            curr_cls = "bar-base"
        elif mode == hero_mode:
            curr_cls = "bar-hero"
        else:
            curr_cls = "bar-curr"
        out.append(bar(x0, ry + 12.0, sx(new_s) - x0, 9.5, curr_cls))

        val_cls = "val-strong" if sig and mode not in ("closed_book", "fulltext") else "val"
        out.append(
            f'<text x="{val_x:.1f}" y="{cy + 4:.1f}" text-anchor="end">'
            f'<tspan class="val-old">{old_s:.2f}</tspan>'
            f'<tspan class="arrow">→</tspan>'
            f'<tspan class="{val_cls}">{new_s:.2f}</tspan></text>'
        )
        d_txt = fmt_sign(delta, ".2f") + ("*" if sig else "")
        d_cls = "delta-pos" if sig else "delta-muted"
        out.append(
            f'<text class="{d_cls}" x="{del_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(d_txt)}</text>'
        )

    return out, bot


def _panel_researchqa(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("A", t["rqa_head"], t["rqa_sub"], y0)
    mid_x = W / 2.0
    hdr_y = y0 + 24.0
    top = y0 + 34.0

    left, l_bot = _draw_score_subpanel(
        RQA_PAPER_FA, PAD, mid_x - 14, top, hdr_y, t["rqa_left_col"], "enhanced", row_h=26.0
    )
    out.extend(left)
    out.append(line("rule", mid_x, hdr_y - 10, mid_x, l_bot + 16))

    right, r_bot = _draw_score_subpanel(
        RQA_LIB_FA,
        mid_x + 16,
        X_RIGHT,
        top + 16.0,
        hdr_y,
        t["rqa_right_col"],
        "default",
        row_h=30.0,
    )
    out.extend(right)

    note_y = max(l_bot, r_bot) + 30.0
    out.append(f'<text class="sub-foot" x="{PAD}" y="{note_y:.1f}">{esc(t["rqa_note"])}</text>')
    sep_y = note_y + 13.0
    out.append(line("rule", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 24.0


def _panel_multihop(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("B", t["mhr_head"], t["mhr_sub"], y0)
    mid_x = W / 2.0
    hdr_y = y0 + 24.0
    top = y0 + 34.0

    left, l_bot = _draw_score_subpanel(
        MHR_FA_ROWS, PAD, mid_x - 14, top, hdr_y, t["mhr_fa_col"], "deep_thinking", row_h=27.0
    )
    out.extend(left)
    out.append(line("rule", mid_x, hdr_y - 10, mid_x, l_bot + 16))

    # 右半：官方 Hits@4 (0–1)
    rx_base = mid_x + 16
    r_lbl_x = rx_base + 92
    r_x0 = rx_base + 102
    r_x1 = X_RIGHT - 134
    r_val_x = X_RIGHT - 50
    r_del_x = X_RIGHT

    def rsx(v: float) -> float:
        return r_x0 + v * (r_x1 - r_x0)

    r_top = top + 15.0
    r_row_h = 29.0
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
            f'<text class="tick" x="{tx:.1f}" y="{r_bot + 13:.1f}" '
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
            f'text-anchor="end">{esc(mode)}</text>'
        )
        out.append(bar(r_x0, ry + 5.5, rsx(old_h) - r_x0, 5.5, "bar-prev"))
        curr_cls = "bar-hero" if mode == "deep_thinking" else "bar-curr"
        out.append(bar(r_x0, ry + 13.0, rsx(new_h) - r_x0, 9.5, curr_cls))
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

    note_y = max(l_bot, r_bot) + 30.0
    out.append(
        f'<text class="sub-foot" x="{PAD}" y="{note_y:.1f}">'
        f'{esc(t["mhr_evid_note"])}</text>'
    )
    sep_y = note_y + 13.0
    out.append(line("rule", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 24.0


def _panel_frames(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("C", t["frames_head"], t["frames_sub"], y0)

    label_x = PAD + 104
    x0 = PAD + 116
    x1 = PAD + 528
    col_val_x = PAD + 640
    col_delta_x = PAD + 712
    col_cov_x = X_RIGHT

    def sx(pct: float) -> float:
        return x0 + (pct / 100.0) * (x1 - x0)

    hdr_y = y0 + 24.0
    plot_top = y0 + 32.0
    row_h = 27.0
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
            f'<text class="tick" x="{tx:.1f}" y="{plot_bot + 13:.1f}" '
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

    for idx, (mode, old_v, new_v, delta, sig, old_cov, new_cov, cov_sig) in enumerate(FRAMES_ROWS):
        ry = plot_top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(line("row-sep", PAD, ry, X_RIGHT, ry))

        lbl_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{label_x}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(mode)}</text>'
        )

        out.append(bar(x0, ry + 4.5, sx(old_v) - x0, 5.5, "bar-prev"))
        if mode == "closed_book":
            curr_cls = "bar-base"
        elif mode == "deep_thinking":
            curr_cls = "bar-hero"
        else:
            curr_cls = "bar-curr"
        out.append(bar(x0, ry + 12.0, sx(new_v) - x0, 9.5, curr_cls))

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
            cov_txt = f"{old_cov}→{new_cov}%" + ("*" if cov_sig else "")
            out.append(
                f'<text class="val-strong" x="{col_cov_x:.1f}" y="{cy + 4:.1f}" '
                f'text-anchor="end">{esc(cov_txt)}</text>'
            )

    sep_y = plot_bot + 26.0
    out.append(line("rule", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 24.0


def _draw_halluc_subpanel(
    rows: list[tuple[str, float, float, float, bool]],
    ds_labels: dict[str, str],
    x_base: float,
    x_right: float,
    top: float,
    hdr_y: float,
    col_head: str,
    bar_cls: str,
) -> tuple[list[str], float]:
    """绘制幻觉率子图（0–40%，越低越好，负差值标绿）。"""
    out: list[str] = []
    lbl_x = x_base + 104
    x0 = x_base + 112
    x1 = x_right - 134
    val_x = x_right - 52
    del_x = x_right
    row_h = 26.0
    max_pct = 40.0

    def sx(pct: float) -> float:
        return x0 + min(pct, max_pct) / max_pct * (x1 - x0)

    bot = top + row_h * len(rows)
    out.append(f'<text class="col-head" x="{x0:.1f}" y="{hdr_y:.1f}">{esc(col_head)}</text>')
    for tick in (0, 10, 20, 30, 40):
        tx = sx(tick)
        out.append(line("axis" if tick == 0 else "grid", tx, top, tx, bot))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{bot + 13:.1f}" '
            f'text-anchor="middle">{tick}%</text>'
        )

    for idx, (ds_key, old_p, new_p, delta, sig) in enumerate(rows):
        ry = top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(line("row-sep", x_base, ry, x_right, ry))

        out.append(
            f'<text class="mode" x="{lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(ds_labels[ds_key])}</text>'
        )
        out.append(bar(x0, ry + 4.5, sx(old_p) - x0, 5.5, "bar-prev"))
        out.append(bar(x0, ry + 12.0, sx(new_p) - x0, 9.5, bar_cls))

        out.append(
            f'<text x="{val_x:.1f}" y="{cy + 4:.1f}" text-anchor="end">'
            f'<tspan class="val-old">{old_p:.1f}</tspan>'
            f'<tspan class="arrow">→</tspan>'
            f'<tspan class="val-strong">{new_p:.1f}%</tspan></text>'
        )
        d_txt = fmt_sign(delta, ".1f") + ("*" if sig else "")
        d_cls = "delta-pos" if sig else "delta-muted"
        out.append(
            f'<text class="{d_cls}" x="{del_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(d_txt)}</text>'
        )

    return out, bot


def _panel_hallucination(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("D", t["halluc_head"], t["halluc_sub"], y0)
    mid_x = W / 2.0
    hdr_y = y0 + 24.0
    top = y0 + 34.0

    left, l_bot = _draw_halluc_subpanel(
        HALLUC_ENHANCED, t["ds"], PAD, mid_x - 14, top, hdr_y, t["halluc_left_col"], "bar-curr"
    )
    out.extend(left)
    out.append(line("rule", mid_x, hdr_y - 10, mid_x, l_bot + 16))

    right, r_bot = _draw_halluc_subpanel(
        HALLUC_DEEP, t["ds"], mid_x + 16, X_RIGHT, top, hdr_y, t["halluc_right_col"], "bar-hero"
    )
    out.extend(right)

    note_y = max(l_bot, r_bot) + 30.0
    out.append(f'<text class="sub-foot" x="{PAD}" y="{note_y:.1f}">{esc(t["halluc_note"])}</text>')
    sep_y = note_y + 13.0
    out.append(line("rule", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 24.0


def _panel_scholarqa(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = panel_header("E", t["sqa_head"], t["sqa_sub"], y0)
    mid_x = W / 2.0
    hdr_y = y0 + 24.0
    top = y0 + 33.0
    row_h = 27.0
    bot = top + row_h * len(QASA_ROWS)

    l_lbl_x = PAD + 92
    l_x0 = PAD + 102
    l_x1 = PAD + 226
    l_val_x = PAD + 234

    rx_base = mid_x + 16
    r_lbl_x = rx_base + 92
    r_x0 = rx_base + 102
    r_x1 = rx_base + 226
    r_val_x = rx_base + 234

    out.append(
        f'<text class="col-head" x="{l_x0:.1f}" y="{hdr_y:.1f}">{esc(t["sqa_left_col"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{r_x0:.1f}" y="{hdr_y:.1f}">{esc(t["sqa_right_col"])}</text>'
    )
    out.append(line("rule", mid_x, hdr_y - 10, mid_x, bot + 16))

    for tick in (0, 25, 50, 75, 100):
        lx_t = l_x0 + (tick / 100.0) * (l_x1 - l_x0)
        rx_t = r_x0 + (tick / 100.0) * (r_x1 - r_x0)
        cls = "axis" if tick == 0 else "grid"
        out.append(line(cls, lx_t, top, lx_t, bot))
        out.append(
            f'<text class="tick" x="{lx_t:.1f}" y="{bot + 13:.1f}" '
            f'text-anchor="middle">{tick}</text>'
        )
        out.append(line(cls, rx_t, top, rx_t, bot))
        out.append(
            f'<text class="tick" x="{rx_t:.1f}" y="{bot + 13:.1f}" '
            f'text-anchor="middle">{tick}</text>'
        )

    for idx, ((mode, q_f1, q_hit, q_rl), (_, m_f1, m_ep, m_pr)) in enumerate(
        zip(QASA_ROWS, MULTI_ROWS, strict=True)
    ):
        ry = top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(line("row-sep", PAD, ry, mid_x - 16, ry))
            out.append(line("row-sep", rx_base, ry, X_RIGHT, ry))

        is_best = mode == "default"
        mcls = "mode-strong" if is_best else "mode"
        vcls = "val-strong" if is_best else "val"

        # 左半：QASA
        out.append(
            f'<text class="{mcls}" x="{l_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(mode)}</text>'
        )
        lw = (q_f1 / 100.0) * (l_x1 - l_x0)
        out.append(bar(l_x0, cy - 5.0, lw, 10.0, "bar-hero" if is_best else "bar-curr"))
        q_ann = t["sqa_qasa_ann"].format(hit=q_hit, rl=q_rl)
        out.append(
            f'<text x="{l_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="{vcls}">{q_f1:.1f}</tspan>'
            f'<tspan class="muted-sm" dx="6">{esc(q_ann)}</tspan></text>'
        )

        # 右半：Multi
        out.append(
            f'<text class="{mcls}" x="{r_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(mode)}</text>'
        )
        rw = (m_f1 / 100.0) * (r_x1 - r_x0)
        out.append(bar(r_x0, cy - 5.0, rw, 10.0, "bar-sec-hero" if is_best else "bar-sec"))
        m_ann = t["sqa_multi_ann"].format(ep=m_ep, pr=m_pr)
        out.append(
            f'<text x="{r_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="{vcls}">{m_f1:.1f}</tspan>'
            f'<tspan class="muted-sm" dx="6">{esc(m_ann)}</tspan></text>'
        )

    note_y = bot + 30.0
    out.append(f'<text class="sub-foot" x="{PAD}" y="{note_y:.1f}">{esc(t["sqa_note"])}</text>')
    sep_y = note_y + 13.0
    out.append(line("rule-heavy", PAD, sep_y, X_RIGHT, sep_y))
    return out, sep_y + 19.0


def _footer(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out = [
        f'<text class="foot" x="{PAD}" y="{y0:.1f}">{esc(t["foot1"])}</text>',
        f'<text class="foot" x="{PAD}" y="{y0 + 16:.1f}">{esc(t["foot2"])}</text>',
    ]
    return out, y0 + 34.0


def render(lang: str) -> str:
    t = COPY[lang]
    parts: list[str] = []

    p, y = _header(t)
    parts.extend(p)
    p, y = _panel_researchqa(t, y)
    parts.extend(p)
    p, y = _panel_multihop(t, y)
    parts.extend(p)
    p, y = _panel_frames(t, y)
    parts.extend(p)
    p, y = _panel_hallucination(t, y)
    parts.extend(p)
    p, y = _panel_scholarqa(t, y)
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
