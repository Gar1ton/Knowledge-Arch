"""配色令牌的约束：主题名三处一致、旧主题都有去处、各主题明暗下文字对比度达标、强调色不撞状态色。

直接解析 ds-tokens.css 的公式计算，不需要浏览器。"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "frontend"
CSS = (ROOT / "styles/ds-tokens.css").read_text(encoding="utf-8")
THEME_TS = (ROOT / "lib/theme.ts").read_text(encoding="utf-8")
LAYOUT = (ROOT / "app/layout.tsx").read_text(encoding="utf-8")
THEMES = ("graphite", "mist", "plum")
OLD_THEMES = ("nox", "juno", "augustus", "selune", "venus", "folio")


def _block(selector: str) -> dict[str, str]:
    body = CSS.split(f"\n{selector} {{", 1)[1].split("}", 1)[0]
    return dict(re.findall(r"--([\w-]+):\s*([^;]+);", re.sub(r"/\*.*?\*/", "", body, flags=re.S)))


def _tokens(theme: str, dark: bool) -> dict[str, str]:
    seed = f':root, [data-theme="{theme}"]' if theme == "graphite" else f'[data-theme="{theme}"]'
    tokens = {**_block(seed), **_block(":root, [data-theme]")}
    return {**tokens, **_block(".dark, .dark [data-theme]")} if dark else tokens


def _number(text: str, tokens: dict[str, str]) -> float:
    text = re.sub(r"var\(--([\w-]+)\)", lambda m: tokens[m[1]], text)
    product = 1.0
    for factor in text.removeprefix("calc(").rstrip(")").split("*"):
        product *= float(factor)
    return product


def _rgb(name: str, tokens: dict[str, str]) -> tuple[float, ...]:
    """令牌 → 线性 sRGB（只处理派生块里用到的写法：#hex、var()、oklch()）。"""
    value = tokens[name].strip()
    if value.startswith("#"):
        parts = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        return tuple(p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
    if value.startswith("var("):
        return _rgb(value[6:-1], tokens)
    from math import cos, radians, sin

    args = re.findall(r"calc\([^()]*(?:var\([^)]*\)[^()]*)*\)|var\([^)]*\)|[\d.]+",
                      value.removeprefix("oklch("))
    light, chroma, hue = (_number(a, tokens) for a in args[:3])
    a, b = chroma * cos(radians(hue)), chroma * sin(radians(hue))
    l_ = (light + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (light - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (light - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
              -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
              -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_)
    return tuple(min(1.0, max(0.0, c)) for c in linear)


def _contrast(a: str, b: str, tokens: dict[str, str]) -> float:
    light, dark = sorted((sum(w * c for w, c in zip((0.2126, 0.7152, 0.0722), _rgb(n, tokens)))
                          for n in (a, b)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("dark", [False, True])
def test_text_is_readable_on_every_surface_it_sits_on(theme: str, dark: bool) -> None:
    tokens = _tokens(theme, dark)
    grounds = ("surface", "surface-hover", "bg", "bg-inset")
    texts = ("heading", "fg", "fg-muted", "fg-subtle")
    pairs = [(text, ground) for text in texts for ground in grounds]
    pairs += [(c, "surface") for c in ("accent", "ok", "warn", "danger", "info", "cat-external")]
    pairs += [("accent", "accent-soft"), ("accent-fg", "accent"), ("danger-fg", "danger"),
              ("select-fg", "select-bg"), ("select-muted", "select-bg")]
    low = {f"{a} on {b}": round(_contrast(a, b, tokens), 2) for a, b in pairs
           if _contrast(a, b, tokens) < 4.5}
    assert not low


@pytest.mark.parametrize("theme", THEMES)
def test_accent_hue_keeps_away_from_ok_warn_and_danger(theme: str) -> None:
    accent = float(_tokens(theme, False)["a-h"])
    for status in (152, 62, 27):
        assert min(abs(accent - status), 360 - abs(accent - status)) >= 40


def test_theme_names_agree_and_every_old_theme_has_a_successor() -> None:
    assert re.search(r'THEMES[^=]*= \["graphite", "mist", "plum"\]', THEME_TS)
    script = LAYOUT.split("var m={", 1)[1].split("}", 1)[0].replace(":d", ':"graphite"')
    in_layout = dict(re.findall(r'(\w+):"(\w+)"', script))
    in_ts = dict(re.findall(r'(\w+): "(\w+)"', THEME_TS.split("RENAMED", 1)[1].split("};", 1)[0]))
    assert set(in_ts) == set(OLD_THEMES)
    assert in_layout == {**{t: t for t in THEMES}, **in_ts}
