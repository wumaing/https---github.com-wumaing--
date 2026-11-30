# -*- coding: utf-8 -*-
"""
pytest 公共夹具。

三条硬规矩（写用例时请遵守）：
1. 不许 os.chdir —— 用 pathlib 算路径，否则并行跑用例会互相踩；
2. 不许碰项目根的 config.json / templates / macros / scripts ——
   一律用 tmp_path，并把 GAMEAUTO_CONFIG 指过去；
3. 不许驱动真实键鼠 —— inputs 里的发送函数一律 monkeypatch 成记录器。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def project_root() -> Path:
    return ROOT


@pytest.fixture
def tmp_config(tmp_path, monkeypatch) -> Path:
    """把配置读写重定向到临时目录；返回配置文件路径。"""
    path = tmp_path / "config.json"
    monkeypatch.setenv("GAMEAUTO_CONFIG", str(path))
    return path


@pytest.fixture
def fake_inputs(monkeypatch):
    """
    把 inputs 里真正会发 SendInput 的函数换成记录器。
    返回一个 dict：{"events": [(名字, 参数...), ...]}
    """
    from modules import inputs as inputs_module

    events: list[tuple] = []

    def rec(name):
        def _inner(*args, **kwargs):
            events.append((name, args, kwargs))
        return _inner

    for name in ("key_down", "key_up", "press", "combo", "click_atomic", "move_to",
                 "move_human", "click", "release_all", "mouse_down", "mouse_up",
                 "move_and_down", "wheel", "key_down_scan", "key_up_scan"):
        monkeypatch.setattr(inputs_module, name, rec(name))
    monkeypatch.setattr(inputs_module, "get_cursor_pos", lambda: (0, 0))
    return {"events": events}
