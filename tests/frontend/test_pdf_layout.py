"""PDF 阅读器版面与缩放计算 pdfLayout.ts 的契约测试（node 转译后直接调用，无 node 则跳过）。"""
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
A4 = {"width": 595, "height": 842}

_SCRIPT = r"""
const fs = require("node:fs"), path = require("node:path");
const ts = require(path.join(process.cwd(), "frontend/node_modules/typescript"));
const source = fs.readFileSync(path.join(process.cwd(), "frontend/lib/pdfLayout.ts"), "utf8");
const module_ = { exports: {} };
new Function("exports", ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText)(module_.exports);
const calls = JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(calls.map(([fn, ...args]) => module_.exports[fn](...args))));
"""


def call(*calls: list[Any]) -> list[Any]:
    """一次跑多个 [函数名, 参数…]，返回各自结果（只起一个 node 进程）。"""
    if shutil.which("node") is None:
        pytest.skip("node is not available")
    if not (ROOT / "frontend/node_modules/typescript").exists():
        pytest.skip("frontend TypeScript dependency is not installed")
    result = subprocess.run(["node", "-e", _SCRIPT, json.dumps(calls)], cwd=ROOT, check=True,
                            capture_output=True, text=True)
    return json.loads(result.stdout)


def test_spreads_pair_pages_and_keep_the_cover_alone() -> None:
    assert call(["spreadOf", 3, 24, "single"], ["spreadOf", 4, 24, "double"],
                ["spreadOf", 1, 24, "cover"], ["spreadOf", 3, 24, "cover"],
                ["spreadOf", 24, 24, "cover"], ["spreadOf", 5, 5, "double"],
                ) == [[3, 3], [3, 4], [1, 1], [2, 3], [24, 24], [5, 5]]


def test_facing_pages_sit_left_and_right() -> None:
    assert call(["pageColumn", 1, "double"], ["pageColumn", 2, "double"],
                ["pageColumn", 1, "cover"], ["pageColumn", 2, "cover"],
                ["pageColumn", 2, "single"]) == [1, 2, 2, 1, 1]


def test_stepping_moves_a_whole_spread_and_stops_at_the_ends() -> None:
    assert call(["stepSpread", 2, 24, "double", 1], ["stepSpread", 4, 24, "double", -1],
                ["stepSpread", 1, 24, "cover", 1], ["stepSpread", 3, 24, "cover", -1],
                ["stepSpread", 2, 24, "double", -1], ["stepSpread", 24, 24, "single", 1],
                ) == [3, 1, 2, 1, None, None]


def test_wheel_zoom_is_symmetric_and_gentle_for_pinches() -> None:
    inward, outward, pinch, lines, still = call(
        ["wheelZoomFactor", -120], ["wheelZoomFactor", 120], ["wheelZoomFactor", -4],
        ["wheelZoomFactor", -3, 1], ["wheelZoomFactor", 0])
    assert inward > 1 and inward * outward == pytest.approx(1)     # 放大一格再缩小一格回到原处
    assert 1 < pinch < 1.05 and lines == inward and still == 1


def test_double_page_fits_the_whole_spread_single_page_fits_the_width() -> None:
    wide = {"width": 1600, "height": 900}
    single, double, double_width, tiny, huge = call(
        ["fitScale", wide, A4, "single"], ["fitScale", wide, A4, "double"],
        ["fitScale", wide, A4, "double", True],
        ["fitScale", {"width": 200, "height": 100}, A4, "double"], ["clampScale", 99])
    assert single == pytest.approx(1600 / 595, abs=0.001)
    assert double == pytest.approx(900 / 842, abs=0.001)           # 高度不够时按高度
    assert double_width == pytest.approx((1600 - 6) / 1190, abs=0.001)
    assert (tiny, huge) == (0.25, 4)
