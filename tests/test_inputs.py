# -*- coding: utf-8 -*-
"""键名解析：虚拟键码与"扩展键"标志。"""
from __future__ import annotations

import pytest

from modules import inputs


@pytest.mark.parametrize("name,vk,extended", [
    ("a", ord("A"), False),
    ("A", ord("A"), False),
    ("z", ord("Z"), False),
    ("0", ord("0"), False),
    ("9", ord("9"), False),
    ("f1", 0x70, False),
    ("F12", 0x7B, False),
    ("f24", 0x87, False),
    ("space", 0x20, False),
    ("enter", 0x0D, False),
    ("shift", 0x10, False),
    ("ctrl", 0x11, False),
    ("control", 0x11, False),
    ("alt", 0x12, False),
    ("esc", 0x1B, False),
    ("  f9  ", 0x78, False),
    # 扩展键：不加标志会和数字小键盘的同号键混在一起
    ("left", 0x25, True),
    ("up", 0x26, True),
    ("right", 0x27, True),
    ("down", 0x28, True),
    ("home", 0x24, True),
    ("delete", 0x2E, True),
])
def test_resolve_key(name, vk, extended):
    assert inputs._resolve_key(name) == (vk, extended)


@pytest.mark.parametrize("bad", ["", "   ", "f25", "notakey", "ab", None])
def test_resolve_key_rejects(bad):
    with pytest.raises(ValueError):
        inputs._resolve_key(bad)
