"""进程级分配器设置：mimalloc 立即归还空闲页，且早于 pyarrow 加载（P36 P1）。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from ka_server import allocator

_REPO = Path(__file__).resolve().parents[2]


def test_purge_delay_defaults_to_zero(monkeypatch) -> None:
    monkeypatch.delenv(allocator.PURGE_DELAY_ENV, raising=False)
    assert allocator.release_idle_memory_promptly() == "0"
    assert os.environ[allocator.PURGE_DELAY_ENV] == "0"


def test_user_setting_is_kept(monkeypatch) -> None:
    monkeypatch.setenv(allocator.PURGE_DELAY_ENV, "250")
    assert allocator.release_idle_memory_promptly() == "250"


def test_importing_ka_server_sets_it_before_pyarrow_loads() -> None:
    env = {k: v for k, v in os.environ.items() if k != allocator.PURGE_DELAY_ENV}
    code = (
        "import sys, os, ka_server\n"
        "print(os.environ.get('MIMALLOC_PURGE_DELAY'), 'pyarrow' in sys.modules)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_REPO, env=env, capture_output=True, text=True, check=True,
    ).stdout.split()
    assert out == ["0", "False"]
