"""数据流画布版面 flowLayout.ts 的契约测试（node 转译后直接调用，无 node 则跳过）。"""
import json
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]

_SCRIPT = r"""
const fs = require("node:fs"), path = require("node:path");
const ts = require(path.join(process.cwd(), "frontend/node_modules/typescript"));
const file = path.join(process.cwd(), "frontend/components/flow/flowLayout.ts");
const source = fs.readFileSync(file, "utf8");
const m = { exports: {} };
new Function("exports", ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText)(m.exports);
const L = m.exports;
const rivers = (off) => L.layoutRivers(new Set(off)).map((r) => ({
  ...r, points: Array.from({ length: 61 }, (_, i) => L.pointOn(r.curve, i / 60)),
}));
process.stdout.write(JSON.stringify({
  w: L.NODE_W, h: L.NODE_H, world: L.WORLD, position: L.POSITION,
  all: rivers([]), some: rivers(["zotero", "graph", "r2", "notion"]),
  relatedEmbedding: [...L.related("embedding")].sort(),
}));
"""


@lru_cache(maxsize=1)
def layout() -> dict[str, Any]:
    if shutil.which("node") is None:
        pytest.skip("node is not available")
    if not (ROOT / "frontend/node_modules/typescript").exists():
        pytest.skip("frontend TypeScript dependency is not installed")
    result = subprocess.run(["node", "-e", _SCRIPT], cwd=ROOT, check=True,
                            capture_output=True, text=True)
    return json.loads(result.stdout)


def test_nodes_fit_the_canvas_and_do_not_overlap() -> None:
    d = layout()
    boxes = list(d["position"].values())
    for i, a in enumerate(boxes):
        assert 0 <= a["x"] <= d["world"]["w"] - d["w"] and 0 <= a["y"] <= d["world"]["h"] - d["h"]
        for b in boxes[i + 1:]:
            assert abs(a["x"] - b["x"]) >= d["w"] or abs(a["y"] - b["y"]) >= d["h"]


@pytest.mark.parametrize("case", ["all", "some"])
def test_no_river_crosses_an_unrelated_node(case: str) -> None:
    d = layout()
    for river in d[case]:
        half = river["width"] / 2
        for name, box in d["position"].items():
            if name in (river["from"], river["to"]):
                continue
            hit = [p for p in river["points"]
                   if box["x"] < p["x"] < box["x"] + d["w"]
                   and box["y"] - half < p["y"] < box["y"] + d["h"] + half]
            assert not hit, f"{river['key']} crosses {name}"


@pytest.mark.parametrize("case", ["all", "some"])
def test_trunk_between_level_nodes_is_straight(case: str) -> None:
    d = layout()
    level = [r for r in d[case] if r.get("main")
             and d["position"][r["from"]]["y"] == d["position"][r["to"]]["y"]]
    assert level
    for river in level:
        assert river["ends"][0]["y"] == pytest.approx(river["ends"][1]["y"])


@pytest.mark.parametrize("case", ["all", "some"])
def test_rivers_sharing_a_side_stay_apart_and_on_the_node(case: str) -> None:
    d = layout()
    for end, index in (("from", 0), ("to", 1)):
        for name, box in d["position"].items():
            slots = sorted((r["ends"][index]["y"], r["width"]) for r in d[case]
                           if r[end] == name and not r["idle"] and r["to"] != "notion")
            for y, width in slots:
                assert box["y"] <= y - width / 2 and y + width / 2 <= box["y"] + d["h"]
            for (y1, w1), (y2, w2) in zip(slots, slots[1:], strict=False):
                assert y2 - y1 >= (w1 + w2) / 2


def test_disabled_stages_keep_only_a_hairline() -> None:
    idle = {r["key"] for r in layout()["some"] if r["idle"]}
    assert idle == {"zotero-ingest", "ingest-r2", "vector_store-graph", "graph-ask", "ask-notion"}
    assert all((r["bed"] == "") == r["idle"] for r in layout()["some"])


def test_vertical_river_has_its_full_width() -> None:
    river = next(r for r in layout()["all"] if r["key"] == "ask-notion")
    xs = [float(x) for x in re.findall(r"(-?[\d.]+) -?[\d.]+", river["bed"])]
    assert max(xs) - min(xs) == pytest.approx(river["width"])


def test_related_stages_follow_the_water_both_ways() -> None:
    related = layout()["relatedEmbedding"]
    assert {"zotero", "ingest", "providers", "vector_store", "ask", "notion"} <= set(related)
    assert not {"external", "r2", "models"} & set(related)
