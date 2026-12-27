"""前端构建与启动都不依赖外部字体服务。

2026-12-27 的 CI 失败：`next/font/google` 在构建时现下载字体，Google 返回的地址没有扩展名，整个构建
报错退出；同一份代码几十分钟前还是绿的。字体改为随仓库自带后，用这里防止再引回来。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_REMOTE_FONTS = ("next/font/google", "fonts.googleapis.com", "fonts.gstatic.com")


def test_frontend_sources_do_not_load_fonts_from_the_network() -> None:
    listed = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "frontend"],
        cwd=ROOT,
    ).decode().split("\0")
    offenders = [
        f"{rel}: {needle}"
        for rel in listed
        if rel.endswith((".ts", ".tsx", ".css", ".html", ".mjs", ".js")) and (ROOT / rel).is_file()
        for needle in _REMOTE_FONTS
        # 说明里提到名字没关系，真正引用时才算：import / url(...) / href。
        if any(
            needle in line and any(mark in line for mark in ("import ", "url(", "href", "from "))
            for line in (ROOT / rel).read_text(encoding="utf-8").splitlines()
        )
    ]
    assert offenders == []


def test_bundled_fonts_ship_with_their_licenses() -> None:
    fonts = ROOT / "frontend" / "app" / "fonts"
    for family in ("PTSans", "JetBrainsMono"):
        assert list(fonts.glob(f"{family}*.woff2")), family
        assert "SIL Open Font License" in (fonts / f"OFL-{family}.txt").read_text("utf-8"), family
