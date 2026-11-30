# -*- coding: utf-8 -*-
"""热键的解析与展示：存储格式 ctrl+shift+z ↔ 展示格式 Ctrl + Shift + Z。

这几个函数是纯函数，不碰 Tk、不碰 keyboard 库，最值得先钉住。
"""
from __future__ import annotations

import pytest

app_module = pytest.importorskip("app")


# ---------------------------------------------------------------------------
# _hk_pretty：存储串 → 展示串
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("combo,expected", [
    ("f9", "F9"),
    ("F9", "F9"),
    ("ctrl+shift+z", "Ctrl + Shift + Z"),
    ("shift+z", "Shift + Z"),
    ("ctrl+a", "Ctrl + A"),
    ("alt+shift+f1", "Alt + Shift + F1"),
    ("space", "Space"),
    ("page up", "Page Up"),
    ("", "—"),
    (None, "—"),
])
def test_hk_pretty(combo, expected):
    assert app_module._hk_pretty(combo) == expected


def test_hk_pretty_modifier_order_is_fixed():
    """不管存储顺序怎么写，展示顺序固定为 Ctrl、Alt、Shift、Win。"""
    assert app_module._hk_pretty("shift+ctrl+a") == "Ctrl + Shift + A"
    assert app_module._hk_pretty("win+alt+ctrl+x") == "Ctrl + Alt + Win + X"


def test_hk_pretty_only_modifier_has_no_key():
    assert app_module._hk_pretty("shift") == "Shift"


# ---------------------------------------------------------------------------
# _hk_normalize：各种写法 → 标准存储串
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("F9", "f9"),
    ("shift+z", "shift+z"),
    ("Shift + Z", "shift+z"),
    ("SHIFT+Z", "shift+z"),
    ("Control + Shift + Z", "ctrl+shift+z"),
    ("ctl+a", "ctrl+a"),
    ("Cmd+Q", "win+q"),
    ("windows+e", "win+e"),
    ("  ctrl  +  alt  +  delete ", "ctrl+alt+delete"),
    ("", ""),
    (None, ""),
])
def test_hk_normalize(text, expected):
    assert app_module._hk_normalize(text) == expected


def test_hk_normalize_is_stable():
    """归一化应该是幂等的，否则每次保存都会抖动。"""
    once = app_module._hk_normalize("Control + Shift + Z")
    assert app_module._hk_normalize(once) == once


# ---------------------------------------------------------------------------
# _hk_check：能不能当主键
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name,expected", [
    ("a", "a"),
    ("Z", "z"),
    ("1", "1"),
    ("f1", "f1"),
    ("F12", "f12"),
    ("space", "space"),
    ("enter", "enter"),
    ("esc", "esc"),
    ("  f9  ", "f9"),
])
def test_hk_check_accepts(name, expected):
    assert app_module._hk_check(name) == expected


@pytest.mark.parametrize("name", [
    "shift", "ctrl", "alt", "win", "f25", "notakey", "", "ab", None,
])
def test_hk_check_rejects(name):
    assert app_module._hk_check(name) == ""


# ---------------------------------------------------------------------------
# 组合键的完整回路
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("combo", ["f9", "shift+z", "ctrl+alt+delete", "alt+shift+f4"])
def test_normalize_then_pretty_roundtrip(combo):
    pretty = app_module._hk_pretty(combo)
    assert app_module._hk_check(pretty.replace(" + ", "+").split("+")[-1])
    assert app_module._hk_normalize(pretty) == combo
