"""生成 README「评测结果」的高信息密度双语图表（`assets/benchmark-zh.svg` / `-en.svg`）。

数据来源：KA_Benchmark s03 / s04 已完成批次（KA `d91a642`，v3.1.0 候选，2026-12-16 核对），
与 `KA_Benchmark/data/handoff_ka_readme.md` 及对应批次 `report.html` 一致。
改数字只改下方数据常量，然后运行：

    python tools/readme_benchmark_chart.py

设计要点：
- 三大已完成评测套件同屏呈现：FRAMES（全量 824 题）、MultiHop-RAG（切片 1，852 题，
  含事实正确性与官方 Hits@4 双子图）、QASA / ScholarQABench（已完成 917 / 1,375 题，
  含引用 F1 与证据命中双子图）。
- 前后版本对照采用「上细下粗」双层横条 + 右侧对齐数值/显著性胶囊，避免图内文字碰撞。
- 外部论文数字以虚线标尺注明「仅看量级」，未完成评测在页脚明确标注「待补」。
- 静态 SVG，自带亮 / 暗两套高对比度主题（`prefers-color-scheme: dark`）与独立背景板。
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
        "aria": "Knowledge Arch v3.1.0 评测结果总览",
        "title": "Knowledge Arch v3.1.0 · 评测结果",
        "subtitle": (
            "黑盒 HTTP 横评 · 回答 arc:chat · 盲评 arc:nexus（均关思考） · KA d91a642"
        ),
        "leg_prev": "上一轮评测",
        "leg_curr": "v3.1.0",
        "leg_ref": "论文量级参照",
        "kpi": [
            (
                "FRAMES · deep_thinking",
                "74.5%",
                "+12.6%*",
                "多跳准确率 · 824 题全量 · 覆盖 91%",
                "blue",
            ),
            (
                "MultiHop-RAG · deep_thinking",
                "4.10 / 5",
                "+0.53*",
                "事实正确性 · 官方 Hits@4 达 0.80",
                "blue",
            ),
            (
                "QASA · 单篇学术问答",
                "77.2",
                "Cite F1",
                "default 引用最佳 · deep 证据命中 79.4%",
                "teal",
            ),
        ],
        "frames_head": "FRAMES · 知识类多跳问答",
        "frames_sub": "824 题全量 · 3,338 篇库 · 对照上次评测 KA b37ba0c",
        "frames_col_metric": "准确率 (%)",
        "frames_col_val": "旧 → 新",
        "frames_col_delta": "变化",
        "frames_col_cov": "金标覆盖",
        "frames_ref_multi": "论文多步 66%",
        "frames_ref_oracle": "论文 Oracle 72.9%",
        "mhr_fa_head": "MultiHop-RAG · 事实正确性 (1–5)",
        "mhr_fa_sub": "切片 1 · 852 题 · 对照 v2.1.2 (38446f4)",
        "mhr_h4_head": "MultiHop-RAG · 官方检索 Hits@4",
        "mhr_h4_sub": "各档返回 6 / 12 / 18 块 · 档位间非完全同口径",
        "mhr_ref_paper": "论文最佳 0.66",
        "mhr_evid_note": "证据命中：default 47.1%* · enhanced 57.6%* · deep 60.5%*",
        "qasa_head": "QASA (ScholarQABench) · 单篇学术问答",
        "qasa_sub": "新接入 · 已完成 917 / 1,375 题（切片 1–2 · 单篇范围）",
        "qasa_left_col": "引用质量 Cite F1（AutoAIS · 0–100）",
        "qasa_right_col": "证据命中率（% · 单篇检索）",
        "qasa_base_note": (
            "无引用基线 ROUGE-L：closed_book 5.7 · fulltext 13.5"
            "（KA 答长段落、金标中位 25 词，故 ROUGE-L 偏低；单篇范围不可与开放检索论文直接比）"
        ),
        "mode": {
            "closed_book": "closed_book",
            "default": "default",
            "enhanced": "enhanced",
            "deep_thinking": "deep_thinking",
        },
        "foot1": (
            "* = 同题配对 bootstrap 95% 区间不含 0。"
            "外部论文参照（FRAMES Gemini-Pro-1.5 / MultiHop-RAG voyage-02）"
            "模型与语料不同，仅看量级。LightRAG 两档本轮未评。"
        ),
        "pending_tag": "待补",
        "foot2": (
            "ResearchQA 切片 1 单篇 / 全库（评测中）"
            " · QASA 第 3 片（458 题） · ScholarQA-Multi（108 题，建库中）"
        ),
    },
    "en": {
        "aria": "Knowledge Arch v3.1.0 benchmark results overview",
        "title": "Knowledge Arch v3.1.0 · Benchmarks",
        "subtitle": (
            "Black-box HTTP eval · arc:chat answering · "
            "arc:nexus blind judge (thinking off) · KA d91a642"
        ),
        "leg_prev": "Previous",
        "leg_curr": "v3.1.0",
        "leg_ref": "Paper ref (scale)",
        "kpi": [
            (
                "FRAMES · deep_thinking",
                "74.5%",
                "+12.6%*",
                "Multi-hop accuracy · 824 full Qs · 91% cov",
                "blue",
            ),
            (
                "MultiHop-RAG · deep_thinking",
                "4.10 / 5",
                "+0.53*",
                "Factual accuracy · Official Hits@4 0.80",
                "blue",
            ),
            (
                "QASA · Single-Paper QA",
                "77.2",
                "Cite F1",
                "Best on default · deep Evid. Hit 79.4%",
                "teal",
            ),
        ],
        "frames_head": "FRAMES · Knowledge-Intensive Multi-Hop QA",
        "frames_sub": "824 full questions · 3,338-article library · vs. prior KA b37ba0c",
        "frames_col_metric": "Accuracy (%)",
        "frames_col_val": "Old → New",
        "frames_col_delta": "Delta",
        "frames_col_cov": "Gold Cov",
        "frames_ref_multi": "Paper multi-step 66%",
        "frames_ref_oracle": "Paper Oracle 72.9%",
        "mhr_fa_head": "MultiHop-RAG · Factual Accuracy (1–5)",
        "mhr_fa_sub": "Slice 1 · 852 Qs · vs. v2.1.2 (38446f4)",
        "mhr_h4_head": "MultiHop-RAG · Official Hits@4",
        "mhr_h4_sub": "6 / 12 / 18 chunks per mode (not strictly apples-to-apples)",
        "mhr_ref_paper": "Paper best 0.66",
        "mhr_evid_note": "Evidence Hit: default 47.1%* · enhanced 57.6%* · deep 60.5%*",
        "qasa_head": "QASA (ScholarQABench) · Single-Paper QA",
        "qasa_sub": "New · 917 / 1,375 Qs completed (slices 1–2 · single-paper)",
        "qasa_left_col": "Citation Quality · Cite F1 (AutoAIS · 0–100)",
        "qasa_right_col": "Evidence Hit Rate (% · single-paper)",
        "qasa_base_note": (
            "No-citation ROUGE-L baselines: closed_book 5.7 · fulltext 13.5 "
            "(KA writes long paragraphs vs. 25-word median gold; "
            "single-paper scope != open retrieval)"
        ),
        "mode": {
            "closed_book": "closed_book",
            "default": "default",
            "enhanced": "enhanced",
            "deep_thinking": "deep_thinking",
        },
        "foot1": (
            "* = paired bootstrap 95% CI excludes 0 · "
            "Paper refs (Gemini-Pro-1.5 / voyage-02) differ in model & corpus (scale only) · "
            "LightRAG not evaluated."
        ),
        "pending_tag": "Pending",
        "foot2": (
            "ResearchQA slice 1 single-paper & full-library (running) · "
            "QASA slice 3 (458 Qs) · ScholarQA-Multi (108 Qs)"
        ),
    },
}

W = 860
PAD = 24
INNER_W = W - PAD * 2  # 812


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt_sign(v: float, fmt: str = ".1f", suffix: str = "") -> str:
    return f"{v:+{fmt}}{suffix}".replace("-", "−")


def rbar(x: float, y: float, w: float, h: float, cls: str, r: float = 3.5) -> str:
    """右端圆角横条，左端贴坐标轴为直角。"""
    w = max(w, 1.0)
    r = min(r, w, h / 2)
    e = x + w
    return (
        f'<path class="{cls}" d="M{x:.1f},{y:.1f} H{e - r:.1f} '
        f'Q{e:.1f},{y:.1f} {e:.1f},{y + r:.1f} V{y + h - r:.1f} '
        f'Q{e:.1f},{y + h:.1f} {e - r:.1f},{y + h:.1f} H{x:.1f} Z"/>'
    )


def pill(
    cx: float, cy: float, w: float, h: float, text: str, bg_cls: str, txt_cls: str
) -> str:
    x = cx - w / 2
    y = cy - h / 2
    return (
        f'<rect class="{bg_cls}" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
        f'rx="{h / 2:.1f}"/>'
        f'<text class="{txt_cls}" x="{cx:.1f}" y="{cy + 3.8:.1f}" text-anchor="middle">'
        f"{esc(text)}</text>"
    )


def _line(cls: str, x1: float, y1: float, x2: float, y2: float) -> str:
    return (
        f'<line class="{cls}" x1="{x1:.1f}" y1="{y1:.1f}" '
        f'x2="{x2:.1f}" y2="{y2:.1f}"/>'
    )


def _header(t: dict[str, Any]) -> tuple[list[str], float]:
    out: list[str] = [
        f'<text class="title" x="{PAD}" y="46">{esc(t["title"])}</text>',
        f'<text class="subtitle" x="{PAD}" y="66">{esc(t["subtitle"])}</text>',
    ]

    ly = 41.0
    rx_end = W - PAD
    ref_w = 78 if t["leg_ref"].isascii() else 76
    curr_w = 46
    prev_w = 60 if t["leg_prev"].isascii() else 68

    x_ref_line = rx_end - ref_w - 18
    x_curr_box = x_ref_line - 14 - curr_w - 14
    x_prev_box = x_curr_box - 14 - prev_w - 14

    out.append(
        f'<rect class="bar-prev" x="{x_prev_box:.1f}" y="{ly - 8:.1f}" '
        f'width="11" height="8" rx="2"/>'
    )
    out.append(
        f'<text class="legend" x="{x_prev_box + 15:.1f}" y="{ly:.1f}">'
        f'{esc(t["leg_prev"])}</text>'
    )
    out.append(
        f'<rect class="bar-curr" x="{x_curr_box:.1f}" y="{ly - 8:.1f}" '
        f'width="11" height="8" rx="2"/>'
    )
    out.append(
        f'<text class="legend" x="{x_curr_box + 15:.1f}" y="{ly:.1f}">'
        f'{esc(t["leg_curr"])}</text>'
    )
    out.append(_line("ref-line", x_ref_line, ly - 4, x_ref_line + 14, ly - 4))
    out.append(
        f'<text class="legend" x="{x_ref_line + 18:.1f}" y="{ly:.1f}">'
        f'{esc(t["leg_ref"])}</text>'
    )
    return out, 84.0


def _kpi_strip(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out: list[str] = []
    gap = 12.0
    cw = (INNER_W - gap * 2) / 3
    ch = 78.0
    for i, (kicker, big, badge, foot, tone) in enumerate(t["kpi"]):
        x = PAD + i * (cw + gap)
        out.append(
            f'<rect class="card" x="{x:.1f}" y="{y0:.1f}" '
            f'width="{cw:.1f}" height="{ch:.1f}" rx="10"/>'
        )
        accent_cls = "accent-teal" if tone == "teal" else "accent-blue"
        out.append(
            f'<rect class="{accent_cls}" x="{x + 14:.1f}" y="{y0:.1f}" '
            f'width="36" height="3" rx="1.5"/>'
        )
        out.append(
            f'<text class="kpi-kicker" x="{x + 14:.1f}" y="{y0 + 21:.1f}">'
            f"{esc(kicker)}</text>"
        )
        out.append(
            f'<text class="kpi-val" x="{x + 14:.1f}" y="{y0 + 50:.1f}">'
            f"{esc(big)}</text>"
        )

        pill_w = max(58.0, len(badge) * 7.4 + 16)
        pill_cx = x + cw - 14 - pill_w / 2
        bg_c = "pill-teal-bg" if tone == "teal" else "pill-pos-bg"
        tx_c = "pill-teal-txt" if tone == "teal" else "pill-pos-txt"
        out.append(pill(pill_cx, y0 + 42.5, pill_w, 21, badge, bg_c, tx_c))

        out.append(
            f'<text class="kpi-foot" x="{x + 14:.1f}" y="{y0 + 68:.1f}">'
            f"{esc(foot)}</text>"
        )

    return out, y0 + ch + 14.0


def _panel_frames(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out: list[str] = []
    ph = 204.0
    out.append(
        f'<rect class="card" x="{PAD}" y="{y0:.1f}" '
        f'width="{INNER_W}" height="{ph:.1f}" rx="10"/>'
    )
    out.append(
        f'<text class="panel-head" x="{PAD + 16}" y="{y0 + 24:.1f}">'
        f'{esc(t["frames_head"])}</text>'
    )
    out.append(
        f'<text class="panel-sub" x="{W - PAD - 16}" y="{y0 + 24:.1f}" '
        f'text-anchor="end">{esc(t["frames_sub"])}</text>'
    )

    label_x = PAD + 118
    x0 = PAD + 130
    x1 = PAD + 558
    col_val_x = PAD + 572
    col_delta_cx = PAD + 694
    col_cov_x = W - PAD - 16

    def sx(pct: float) -> float:
        return x0 + (pct / 100.0) * (x1 - x0)

    hdr_y = y0 + 46.0
    plot_top = y0 + 54.0
    row_h = 31.0
    plot_bot = plot_top + row_h * len(FRAMES_ROWS)

    out.append(
        f'<text class="col-head" x="{x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["frames_col_metric"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{col_val_x:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["frames_col_val"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{col_delta_cx:.1f}" y="{hdr_y:.1f}" '
        f'text-anchor="middle">{esc(t["frames_col_delta"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{col_cov_x:.1f}" y="{hdr_y:.1f}" '
        f'text-anchor="end">{esc(t["frames_col_cov"])}</text>'
    )

    for tick in (0, 25, 50, 75, 100):
        tx = sx(tick)
        out.append(_line("axis" if tick == 0 else "grid", tx, plot_top, tx, plot_bot))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{plot_bot + 14:.1f}" '
            f'text-anchor="middle">{tick}%</text>'
        )

    rx_multi = sx(66.0)
    rx_oracle = sx(72.9)
    out.append(_line("ref-line", rx_multi, plot_top - 2, rx_multi, plot_bot))
    out.append(
        f'<text class="ref-lbl" x="{rx_multi - 5:.1f}" y="{hdr_y:.1f}" '
        f'text-anchor="end">{esc(t["frames_ref_multi"])}</text>'
    )
    out.append(_line("ref-line", rx_oracle, plot_top - 2, rx_oracle, plot_bot))
    out.append(
        f'<text class="ref-lbl" x="{rx_oracle + 5:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["frames_ref_oracle"])}</text>'
    )

    for idx, (mode, old_v, new_v, delta, sig, old_cov, new_cov) in enumerate(FRAMES_ROWS):
        ry = plot_top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(_line("row-sep", PAD + 14, ry, W - PAD - 14, ry))

        lbl_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{label_x}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )

        out.append(rbar(x0, ry + 5.5, sx(old_v) - x0, 6.5, "bar-prev", r=2.0))
        if mode == "closed_book":
            curr_cls = "bar-base"
        elif mode == "deep_thinking":
            curr_cls = "bar-hero"
        else:
            curr_cls = "bar-curr"
        out.append(rbar(x0, ry + 14.0, sx(new_v) - x0, 11.5, curr_cls, r=3.0))

        val_cls = "val-strong" if sig else "val"
        out.append(
            f'<text x="{col_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="val-old">{old_v:.1f}</tspan>'
            f'<tspan class="arrow"> → </tspan>'
            f'<tspan class="{val_cls}">{new_v:.1f}%</tspan></text>'
        )

        d_txt = fmt_sign(delta, ".1f", "%") + ("*" if sig else "")
        if sig:
            out.append(pill(col_delta_cx, cy, 62.0, 19.0, d_txt, "pill-pos-bg", "pill-pos-txt"))
        else:
            out.append(
                f'<text class="delta-muted" x="{col_delta_cx:.1f}" y="{cy + 4:.1f}" '
                f'text-anchor="middle">{esc(d_txt)}</text>'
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
                f'<text class="val-cov-up" x="{col_cov_x:.1f}" y="{cy + 4:.1f}" '
                f'text-anchor="end">{old_cov}→{new_cov}%</text>'
            )

    return out, y0 + ph + 14.0


def _panel_multihop(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out: list[str] = []
    gap = 12.0
    cw = (INNER_W - gap) / 2
    ch = 218.0

    # ── 左子卡：事实正确性 (1–5) ──
    lx = float(PAD)
    out.append(
        f'<rect class="card" x="{lx:.1f}" y="{y0:.1f}" '
        f'width="{cw:.1f}" height="{ch:.1f}" rx="10"/>'
    )
    out.append(
        f'<text class="panel-head" x="{lx + 16:.1f}" y="{y0 + 24:.1f}">'
        f'{esc(t["mhr_fa_head"])}</text>'
    )
    out.append(
        f'<text class="panel-sub" x="{lx + 16:.1f}" y="{y0 + 41:.1f}">'
        f'{esc(t["mhr_fa_sub"])}</text>'
    )

    l_lbl_x = lx + 102
    l_x0 = lx + 110
    l_x1 = lx + 258
    l_val_x = lx + 266
    l_pill_cx = lx + 362

    def lsx(score: float) -> float:
        return l_x0 + (score - 1.0) / 4.0 * (l_x1 - l_x0)

    l_top = y0 + 54.0
    row_h = 32.0
    l_bot = l_top + row_h * len(MHR_FA_ROWS)

    for v in (1, 2, 3, 4, 5):
        tx = lsx(v)
        out.append(_line("axis" if v == 1 else "grid", tx, l_top, tx, l_bot))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{l_bot + 15:.1f}" '
            f'text-anchor="middle">{v}</text>'
        )

    for idx, (mode, old_s, new_s, delta, sig) in enumerate(MHR_FA_ROWS):
        ry = l_top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(_line("row-sep", lx + 14, ry, lx + cw - 14, ry))
        lbl_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{l_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        out.append(rbar(l_x0, ry + 6.0, lsx(old_s) - l_x0, 6.5, "bar-prev", r=2.0))
        if mode == "closed_book":
            curr_cls = "bar-base"
        elif mode == "deep_thinking":
            curr_cls = "bar-hero"
        else:
            curr_cls = "bar-curr"
        out.append(rbar(l_x0, ry + 14.5, lsx(new_s) - l_x0, 11.5, curr_cls, r=3.0))

        val_cls = "val-strong" if sig else "val"
        out.append(
            f'<text x="{l_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="val-old">{old_s:.2f}</tspan>'
            f'<tspan class="arrow">→</tspan>'
            f'<tspan class="{val_cls}">{new_s:.2f}</tspan></text>'
        )
        d_txt = fmt_sign(delta, ".2f") + ("*" if sig else "")
        if sig:
            out.append(pill(l_pill_cx, cy, 50.0, 18.0, d_txt, "pill-pos-bg", "pill-pos-txt"))
        else:
            out.append(
                f'<text class="delta-muted" x="{l_pill_cx:.1f}" y="{cy + 4:.1f}" '
                f'text-anchor="middle">{esc(d_txt)}</text>'
            )

    # ── 右子卡：官方 Hits@4 ──
    rx = lx + cw + gap
    out.append(
        f'<rect class="card" x="{rx:.1f}" y="{y0:.1f}" '
        f'width="{cw:.1f}" height="{ch:.1f}" rx="10"/>'
    )
    out.append(
        f'<text class="panel-head" x="{rx + 16:.1f}" y="{y0 + 24:.1f}">'
        f'{esc(t["mhr_h4_head"])}</text>'
    )
    out.append(
        f'<text class="panel-sub" x="{rx + 16:.1f}" y="{y0 + 41:.1f}">'
        f'{esc(t["mhr_h4_sub"])}</text>'
    )

    r_lbl_x = rx + 102
    r_x0 = rx + 110
    r_x1 = rx + 258
    r_val_x = rx + 266
    r_pill_cx = rx + 362

    def rsx(v: float) -> float:
        return r_x0 + v * (r_x1 - r_x0)

    r_top = y0 + 68.0
    r_row_h = 33.0
    r_bot = r_top + r_row_h * len(MHR_HITS4_ROWS)

    for v in (0.0, 0.25, 0.5, 0.75, 1.0):
        tx = rsx(v)
        out.append(_line("axis" if v == 0.0 else "grid", tx, r_top, tx, r_bot))
        lbl = "0" if v == 0 else ("1" if v == 1 else f"{v:.2f}".rstrip("0"))
        out.append(
            f'<text class="tick" x="{tx:.1f}" y="{r_bot + 15:.1f}" '
            f'text-anchor="middle">{lbl}</text>'
        )

    ref_x = rsx(0.66)
    out.append(_line("ref-line", ref_x, r_top - 4, ref_x, r_bot))
    out.append(
        f'<text class="ref-lbl" x="{ref_x:.1f}" y="{r_top - 7:.1f}" '
        f'text-anchor="middle">{esc(t["mhr_ref_paper"])}</text>'
    )

    for idx, (mode, old_h, new_h, delta) in enumerate(MHR_HITS4_ROWS):
        ry = r_top + idx * r_row_h
        cy = ry + r_row_h / 2
        if idx > 0:
            out.append(_line("row-sep", rx + 14, ry, rx + cw - 14, ry))
        lbl_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{lbl_cls}" x="{r_lbl_x:.1f}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        out.append(rbar(r_x0, ry + 6.5, rsx(old_h) - r_x0, 6.5, "bar-prev", r=2.0))
        curr_cls = "bar-hero" if mode == "deep_thinking" else "bar-curr"
        out.append(rbar(r_x0, ry + 15.0, rsx(new_h) - r_x0, 11.5, curr_cls, r=3.0))

        out.append(
            f'<text x="{r_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="val-old">{old_h:.2f}</tspan>'
            f'<tspan class="arrow">→</tspan>'
            f'<tspan class="val-strong">{new_h:.2f}</tspan></text>'
        )
        out.append(
            pill(r_pill_cx, cy, 46.0, 18.0, fmt_sign(delta, ".2f"), "pill-pos-bg", "pill-pos-txt")
        )

    out.append(
        f'<text class="sub-foot" x="{rx + 16:.1f}" y="{y0 + ch - 13:.1f}">'
        f'{esc(t["mhr_evid_note"])}</text>'
    )
    return out, y0 + ch + 14.0


def _panel_qasa(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out: list[str] = []
    ph = 192.0
    out.append(
        f'<rect class="card" x="{PAD}" y="{y0:.1f}" '
        f'width="{INNER_W}" height="{ph:.1f}" rx="10"/>'
    )
    out.append(
        f'<text class="panel-head" x="{PAD + 16}" y="{y0 + 24:.1f}">'
        f'{esc(t["qasa_head"])}</text>'
    )
    out.append(
        f'<text class="panel-sub" x="{W - PAD - 16}" y="{y0 + 24:.1f}" '
        f'text-anchor="end">{esc(t["qasa_sub"])}</text>'
    )

    hdr_y = y0 + 48.0
    top = y0 + 56.0
    row_h = 28.0
    bot = top + row_h * len(QASA_ROWS)

    l_lbl_x = PAD + 102
    l_x0 = PAD + 110
    l_x1 = PAD + 266
    l_val_x = PAD + 274

    r_lbl_x = PAD + 506
    r_x0 = PAD + 514
    r_x1 = PAD + 670
    r_val_x = PAD + 678

    out.append(
        f'<text class="col-head" x="{l_x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["qasa_left_col"])}</text>'
    )
    out.append(
        f'<text class="col-head" x="{r_x0:.1f}" y="{hdr_y:.1f}">'
        f'{esc(t["qasa_right_col"])}</text>'
    )

    mid_x = PAD + INNER_W / 2 - 4
    out.append(_line("row-sep", mid_x, hdr_y - 10, mid_x, bot + 16))

    for tick in (0, 25, 50, 75, 100):
        lx_t = l_x0 + (tick / 100.0) * (l_x1 - l_x0)
        rx_t = r_x0 + (tick / 100.0) * (r_x1 - r_x0)
        cls = "axis" if tick == 0 else "grid"
        out.append(_line(cls, lx_t, top, lx_t, bot))
        out.append(
            f'<text class="tick" x="{lx_t:.1f}" y="{bot + 14:.1f}" '
            f'text-anchor="middle">{tick}</text>'
        )
        out.append(_line(cls, rx_t, top, rx_t, bot))
        out.append(
            f'<text class="tick" x="{rx_t:.1f}" y="{bot + 14:.1f}" '
            f'text-anchor="middle">{tick}%</text>'
        )

    for idx, (mode, cf1, cprec, crec, ehit, rouge) in enumerate(QASA_ROWS):
        ry = top + idx * row_h
        cy = ry + row_h / 2
        if idx > 0:
            out.append(_line("row-sep", PAD + 14, ry, mid_x - 10, ry))
            out.append(_line("row-sep", mid_x + 12, ry, W - PAD - 14, ry))

        l_mode_cls = "mode-strong" if mode == "default" else "mode"
        out.append(
            f'<text class="{l_mode_cls}" x="{l_lbl_x}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        lw = (cf1 / 100.0) * (l_x1 - l_x0)
        l_bar_cls = "bar-teal-hero" if mode == "default" else "bar-teal"
        out.append(rbar(l_x0, cy - 6.5, lw, 13.0, l_bar_cls, r=3.5))
        l_val_cls = "val-strong" if mode == "default" else "val"
        out.append(
            f'<text x="{l_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="{l_val_cls}">{cf1:.1f}</tspan>'
            f'<tspan class="muted-sm" dx="6">P {cprec:.1f} / R {crec:.1f}</tspan></text>'
        )

        r_mode_cls = "mode-strong" if mode == "deep_thinking" else "mode"
        out.append(
            f'<text class="{r_mode_cls}" x="{r_lbl_x}" y="{cy + 4:.1f}" '
            f'text-anchor="end">{esc(t["mode"][mode])}</text>'
        )
        rw = (ehit / 100.0) * (r_x1 - r_x0)
        r_bar_cls = "bar-indigo-hero" if mode == "deep_thinking" else "bar-indigo"
        out.append(rbar(r_x0, cy - 6.5, rw, 13.0, r_bar_cls, r=3.5))
        r_val_cls = "val-strong" if mode == "deep_thinking" else "val"
        out.append(
            f'<text x="{r_val_x:.1f}" y="{cy + 4:.1f}">'
            f'<tspan class="{r_val_cls}">{ehit:.1f}%</tspan>'
            f'<tspan class="muted-sm" dx="6">ROUGE-L {rouge:.1f}</tspan></text>'
        )

    out.append(
        f'<text class="sub-foot" x="{PAD + 16}" y="{y0 + ph - 12:.1f}">'
        f'{esc(t["qasa_base_note"])}</text>'
    )
    return out, y0 + ph + 14.0


def _footer(t: dict[str, Any], y0: float) -> tuple[list[str], float]:
    out: list[str] = [
        f'<text class="foot" x="{PAD}" y="{y0 + 12:.1f}">{esc(t["foot1"])}</text>',
    ]
    tag = t["pending_tag"]
    tag_w = 54.0 if tag.isascii() else 42.0
    py = y0 + 31.0
    out.append(pill(PAD + tag_w / 2, py - 3.5, tag_w, 18.0, tag, "pill-warn-bg", "pill-warn-txt"))
    out.append(
        f'<text class="foot" x="{PAD + tag_w + 8:.1f}" y="{py:.1f}">'
        f'{esc(t["foot2"])}</text>'
    )
    return out, py + 20.0


def render(lang: str) -> str:
    t = COPY[lang]
    parts: list[str] = []

    p, y = _header(t)
    parts.extend(p)
    p, y = _kpi_strip(t, y)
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
    fill: #334155;
  }
  .bg { fill: #f8fafc; stroke: #e2e8f0; stroke-width: 1; }
  .card { fill: #ffffff; stroke: #e2e8f0; stroke-width: 1; }
  .title { font-size: 17.5px; font-weight: 700; fill: #0f172a; letter-spacing: -0.2px; }
  .subtitle { font-size: 11.5px; fill: #64748b; }
  .legend { font-size: 11px; fill: #475569; }
  .accent-blue { fill: #2563eb; }
  .accent-teal { fill: #0d9488; }
  .kpi-kicker { font-size: 10.5px; font-weight: 600; fill: #64748b; }
  .kpi-val { font-size: 21px; font-weight: 700; fill: #0f172a; letter-spacing: -0.3px; }
  .kpi-foot { font-size: 10.5px; fill: #64748b; }
  .panel-head { font-size: 13.5px; font-weight: 700; fill: #0f172a; }
  .panel-sub { font-size: 11px; fill: #64748b; }
  .col-head { font-size: 10.5px; font-weight: 600; fill: #64748b; }
  .mode { font-size: 11.5px; fill: #475569; }
  .mode-strong { font-size: 11.5px; font-weight: 700; fill: #0f172a; }
  .val { font-size: 11.5px; font-weight: 600; fill: #1e293b; }
  .val-strong { font-size: 11.5px; font-weight: 700; fill: #0f172a; }
  .val-old { font-size: 11px; fill: #94a3b8; }
  .val-cov-up { font-size: 11px; font-weight: 600; fill: #059669; }
  .arrow { font-size: 10.5px; fill: #94a3b8; }
  .delta-muted { font-size: 11px; fill: #64748b; }
  .muted { font-size: 11px; fill: #64748b; }
  .muted-sm { font-size: 10.5px; fill: #64748b; }
  .tick { font-size: 10px; fill: #94a3b8; }
  .sub-foot { font-size: 10.5px; fill: #64748b; }
  .foot { font-size: 10.5px; fill: #64748b; }
  .bar-prev { fill: #cbd5e1; }
  .bar-base { fill: #64748b; }
  .bar-curr { fill: #3b82f6; }
  .bar-hero { fill: #1d4ed8; }
  .bar-teal { fill: #14b8a6; }
  .bar-teal-hero { fill: #0f766e; }
  .bar-indigo { fill: #6366f1; }
  .bar-indigo-hero { fill: #4338ca; }
  .grid { stroke: #f1f5f9; stroke-width: 1; }
  .axis { stroke: #cbd5e1; stroke-width: 1; }
  .row-sep { stroke: #f1f5f9; stroke-width: 1; }
  .ref-line { stroke: #d97706; stroke-width: 1.25; stroke-dasharray: 4 3; opacity: 0.85; }
  .ref-lbl { font-size: 10px; font-weight: 600; fill: #b45309; }
  .pill-pos-bg { fill: #dcfce7; }
  .pill-pos-txt { font-size: 10.5px; font-weight: 700; fill: #15803d; }
  .pill-teal-bg { fill: #ccfbf1; }
  .pill-teal-txt { font-size: 10.5px; font-weight: 700; fill: #0f766e; }
  .pill-warn-bg { fill: #fef3c7; }
  .pill-warn-txt { font-size: 10px; font-weight: 700; fill: #b45309; }
  @media (prefers-color-scheme: dark) {
    text { fill: #cbd5e1; }
    .bg { fill: #0f172a; stroke: #1e293b; }
    .card { fill: #151f32; stroke: #243247; }
    .title, .kpi-val, .panel-head, .mode-strong, .val-strong { fill: #f8fafc; }
    .subtitle, .kpi-kicker, .kpi-foot, .panel-sub, .col-head,
    .muted, .muted-sm, .sub-foot, .foot, .delta-muted { fill: #94a3b8; }
    .legend, .mode { fill: #cbd5e1; }
    .val { fill: #e2e8f0; }
    .val-old, .arrow, .tick { fill: #64748b; }
    .val-cov-up { fill: #34d399; }
    .accent-blue { fill: #60a5fa; }
    .accent-teal { fill: #2dd4bf; }
    .bar-prev { fill: #334155; }
    .bar-base { fill: #64748b; }
    .bar-curr { fill: #3b82f6; }
    .bar-hero { fill: #60a5fa; }
    .bar-teal { fill: #14b8a6; }
    .bar-teal-hero { fill: #2dd4bf; }
    .bar-indigo { fill: #6366f1; }
    .bar-indigo-hero { fill: #818cf8; }
    .grid { stroke: #1e293b; }
    .axis { stroke: #334155; }
    .row-sep { stroke: #1e293b; }
    .ref-line { stroke: #f59e0b; opacity: 0.85; }
    .ref-lbl { fill: #fbbf24; }
    .pill-pos-bg { fill: rgba(16, 185, 129, 0.18); }
    .pill-pos-txt { fill: #34d399; }
    .pill-teal-bg { fill: rgba(45, 212, 191, 0.18); }
    .pill-teal-txt { fill: #2dd4bf; }
    .pill-warn-bg { fill: rgba(245, 158, 11, 0.18); }
    .pill-warn-txt { fill: #fbbf24; }
  }"""

    h_int = int(round(h))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h_int}" '
        f'viewBox="0 0 {W} {h_int}" role="img" aria-label="{esc(t["aria"])}">\n'
        f"<title>{esc(t['aria'])}</title>\n"
        f"<style>{style}\n</style>\n"
        f'<rect class="bg" x="0.5" y="0.5" width="{W - 1}" height="{h_int - 1}" rx="14"/>\n'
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
