# -*- coding: utf-8 -*-
"""宏回放的坐标换算：等比缩放 + 居中留边。

这些数字是实算过的：2560×1600 录的宏放到 1920×1080 上，
scale = min(0.75, 0.675) = 0.675，横向留边 (1920 - 2560*0.675)/2 = 96。
"""
from __future__ import annotations

import pytest

from modules import macro as macro_module
from modules.macro import Player


def _player(macro: dict) -> Player:
    """不启动线程，只造一个能调几何方法的对象。"""
    p = Player.__new__(Player)
    p.macro = macro
    p.log = None
    return p


@pytest.fixture
def no_window(monkeypatch):
    monkeypatch.setattr(macro_module.window, "find_window", lambda title: None)


# ---------------------------------------------------------------------------
# _setup_geometry
# ---------------------------------------------------------------------------
def test_geometry_letterbox_16_10_to_16_9(monkeypatch):
    monkeypatch.setattr(macro_module.window, "find_window", lambda title: 111)
    monkeypatch.setattr(macro_module.window, "get_client_size", lambda hwnd: (1920, 1080))
    p = _player({"window": {"title": "Game", "client_w": 2560, "client_h": 1600}})
    hwnd, scale, ox, oy = p._setup_geometry()
    assert hwnd == 111
    assert scale == pytest.approx(0.675)
    assert (ox, oy) == (96, 0)


def test_geometry_same_size_no_scaling(monkeypatch):
    monkeypatch.setattr(macro_module.window, "find_window", lambda title: 111)
    monkeypatch.setattr(macro_module.window, "get_client_size", lambda hwnd: (1920, 1080))
    p = _player({"window": {"title": "Game", "client_w": 1920, "client_h": 1080}})
    _, scale, ox, oy = p._setup_geometry()
    assert (scale, ox, oy) == (1.0, 0, 0)


def test_geometry_vertical_letterbox(monkeypatch):
    """16:9 的宏放到 4:3 屏上：宽度受限，纵向留边。"""
    monkeypatch.setattr(macro_module.window, "find_window", lambda title: 111)
    monkeypatch.setattr(macro_module.window, "get_client_size", lambda hwnd: (1600, 1200))
    p = _player({"window": {"title": "Game", "client_w": 1920, "client_h": 1080}})
    _, scale, ox, oy = p._setup_geometry()
    assert scale == pytest.approx(1600 / 1920)
    assert ox == 0
    assert oy == pytest.approx((1200 - 1080 * (1600 / 1920)) / 2, abs=1)


def test_geometry_without_window_falls_back_to_one(no_window):
    p = _player({"window": {"title": "Game", "client_w": 2560, "client_h": 1600}})
    assert p._setup_geometry() == (None, 1.0, 0, 0)


def test_geometry_without_title(monkeypatch):
    monkeypatch.setattr(macro_module.window, "find_window", lambda title: 999)
    p = _player({"window": {"client_w": 100, "client_h": 100}})
    assert p._setup_geometry() == (None, 1.0, 0, 0)


def test_geometry_missing_recorded_size(monkeypatch):
    monkeypatch.setattr(macro_module.window, "find_window", lambda title: 111)
    monkeypatch.setattr(macro_module.window, "get_client_size", lambda hwnd: (1920, 1080))
    p = _player({"window": {"title": "Game"}})
    assert p._setup_geometry()[1:] == (1.0, 0, 0)


# ---------------------------------------------------------------------------
# _point
# ---------------------------------------------------------------------------
def test_point_scales_and_offsets(monkeypatch):
    monkeypatch.setattr(macro_module.window, "is_alive", lambda hwnd: True)
    monkeypatch.setattr(macro_module.window, "client_to_screen",
                        lambda hwnd, x, y: (x + 100, y + 50))
    p = _player({})
    x, y = p._point({"x": 1000, "y": 1000}, 111, 0.675, 96, 0)
    assert (x, y) == (771 + 100, 675 + 50)


def test_point_corner_maps_inside_client(monkeypatch):
    """右下角点换算后必须还在 1920×1080 客户区内。"""
    monkeypatch.setattr(macro_module.window, "is_alive", lambda hwnd: True)
    monkeypatch.setattr(macro_module.window, "client_to_screen", lambda hwnd, x, y: (x, y))
    p = _player({})
    x, y = p._point({"x": 2560, "y": 1600}, 111, 0.675, 96, 0)
    assert 0 <= x <= 1920 and 0 <= y <= 1080


def test_point_without_window_raises(monkeypatch):
    """无 hwnd 时裸返回坐标 = 往任意前台窗口上点，必须报错退出而不是放行。"""
    monkeypatch.setattr(macro_module.window, "is_alive", lambda hwnd: False)
    p = _player({})
    with pytest.raises(RuntimeError, match="未绑定目标窗口"):
        p._point({"x": 10, "y": 20}, None, 1.0, 0, 0)


# ---------------------------------------------------------------------------
# key_name
# ---------------------------------------------------------------------------
def test_key_name_known():
    assert macro_module.key_name(0x41, 0) == "a"
    assert macro_module.key_name(0x70, 0) == "f1"


def test_key_name_unknown_format():
    assert macro_module.key_name(0xFE, 0) == "vkfe"


# ---------------------------------------------------------------------------
# macro_dir：设置里的目录要真的生效
# ---------------------------------------------------------------------------
def test_macro_dir_defaults_to_macros(monkeypatch):
    monkeypatch.setattr(macro_module.cfg_module, "load", lambda: {"settings": {}})
    monkeypatch.setattr(macro_module.cfg_module, "resolve_path", lambda p: p)
    assert macro_module.macro_dir() == "macros"


def test_macro_dir_follows_config(tmp_path, monkeypatch):
    custom = str(tmp_path / "我的宏")
    monkeypatch.setattr(macro_module.cfg_module, "load",
                        lambda: {"settings": {"macro_dir": custom}})
    monkeypatch.setattr(macro_module.cfg_module, "resolve_path", lambda p: p)
    folder = macro_module.macro_dir()
    assert folder == custom
    assert tmp_path.joinpath("我的宏").is_dir()


def test_macro_dir_survives_broken_config(monkeypatch):
    monkeypatch.setattr(macro_module.cfg_module, "load",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(macro_module.cfg_module, "resolve_path", lambda p: p)
    assert macro_module.macro_dir() == "macros"
