"""守卫：前端国际化文案完整性、双语键对齐与零孤立键。

1. 每个 SettingSpec 的 label_key 都在桌面文案表（zh 与 en）里有对应条目；
2. `i18n.ts` 与 `i18nDesktop.ts` 的中英文键集合必须 100% 一致；
3. 两张文案表中不得残留零引用的孤立键（动态拼接前缀在此显式登记）。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from engine.papers.tools.registry import SETTINGS_HOME as TOOLS_HOME
from engine.settings.schema import SPECS

ROOT = Path(__file__).resolve().parents[2]
I18N_MAIN = ROOT / "frontend" / "lib" / "i18n.ts"
I18N_DESKTOP = ROOT / "frontend" / "lib" / "i18nDesktop.ts"

# 运行期通过模板字符串或 SettingSpec 动态组装的 i18n 键前缀。
_DYNAMIC_KEY_PREFIXES = (
    "set_",
    "opt_",
    "graph_mode_",
    "tour_",
    "comp_",
    "install_fail_",
    "agent_tab_",
    "agent_tip_",
    "agent_skill_state_",
    "flow_stage_",
    "flow_dep_",
    "models_state_",
    "src_view_",
)


def _table(source: str, marker: str) -> set[str]:
    start = source.index(marker)
    end = re.search(r"\n\}(?:\s+as\s+const)?;", source[start:])
    assert end is not None, f"cannot locate end of {marker}"
    body = source[start : start + end.start()]
    return set(re.findall(r"^\s+([a-zA-Z0-9_]+):", body, re.M))


def test_every_setting_has_zh_and_en_label() -> None:
    source = I18N_DESKTOP.read_text(encoding="utf-8")
    zh = _table(source, "export const DESKTOP_ZH")
    en = _table(source, "export const DESKTOP_EN")
    # 联网工具的设置由工具面板按工具自己的声明显示（工具名 + 设置名），不进文案表。
    labels = {spec.label_key for spec in SPECS if spec.home != TOOLS_HOME}
    assert labels - zh == set()
    assert labels - en == set()


def test_i18n_zh_and_en_keys_match_exactly() -> None:
    main_src = I18N_MAIN.read_text(encoding="utf-8")
    main_zh = _table(main_src, "const zh = {")
    main_en = _table(main_src, "const en:")
    assert main_zh == main_en, f"i18n.ts 中英文键不一致: {sorted(main_zh ^ main_en)}"

    desk_src = I18N_DESKTOP.read_text(encoding="utf-8")
    desk_zh = _table(desk_src, "export const DESKTOP_ZH")
    desk_en = _table(desk_src, "export const DESKTOP_EN")
    assert desk_zh == desk_en, f"i18nDesktop.ts 中英文键不一致: {sorted(desk_zh ^ desk_en)}"


def test_no_orphan_i18n_keys() -> None:
    out = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "frontend/"],
        cwd=ROOT,
    )
    consumer_texts: list[str] = []
    for rel in out.decode().split("\0"):
        if not rel or not rel.endswith((".ts", ".tsx")):
            continue
        if rel in {"frontend/lib/i18n.ts", "frontend/lib/i18nDesktop.ts"}:
            continue
        path = ROOT / rel
        if path.is_file():
            consumer_texts.append(path.read_text(encoding="utf-8"))
    corpus = "\n".join(consumer_texts)

    main_keys = _table(I18N_MAIN.read_text(encoding="utf-8"), "const zh = {")
    desk_keys = _table(I18N_DESKTOP.read_text(encoding="utf-8"), "export const DESKTOP_ZH")

    orphans: list[str] = []
    for source_name, keys in (("i18n.ts", main_keys), ("i18nDesktop.ts", desk_keys)):
        for key in sorted(keys):
            if key.startswith(_DYNAMIC_KEY_PREFIXES):
                continue
            if not re.search(rf'["\'`]{re.escape(key)}["\'`]', corpus):
                orphans.append(f"{source_name}:{key}")

    assert orphans == [], (
        f"发现 {len(orphans)} 个未被引用的孤立 i18n 键（删功能时请同步清理文案）:\n  "
        + "\n  ".join(orphans[:30])
    )
