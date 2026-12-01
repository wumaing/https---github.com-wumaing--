# -*- coding: utf-8 -*-
"""步骤列表拖动排序：插入位置换算 + 跳转目标重映射。

这两块是纯逻辑，不碰 Tk，改坏了脚本逻辑会静默错乱，必须锁住。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import App


def make_steps():
    return [
        {"id": 1, "type": "find_pic"},
        {"id": 2, "type": "if", "cond": "not_found", "goto": 5},
        {"id": 3, "type": "click"},
        {"id": 4, "type": "goto", "target": 1},
        {"id": 5, "type": "key"},
        {"id": 6, "type": "wait"},
    ]


def test_drop_target_forward():
    # 3 步的列表，把第 1 项（src=0）拖到最后（at=3）→ 落在下标 2
    assert App._drop_target(0, 3, 3) == 2


def test_drop_target_backward():
    # 把第 5 项（src=4）拖到最前（at=0）→ 落在下标 0
    assert App._drop_target(4, 0, 6) == 0


def test_drop_target_same_place():
    for src in range(6):
        assert App._drop_target(src, src, 6) == src
        assert App._drop_target(src, src + 1, 6) == src


def test_drop_target_clamped():
    assert App._drop_target(0, 0, 1) == 0
    assert App._drop_target(3, 99, 4) == 3


def test_remap_keeps_jump_pointing_to_same_step():
    before = make_steps()
    after = list(before)
    after[1], after[4] = after[4], after[1]      # if 和 key 互换
    fixed = App._remap_jump_targets(None, before, after)
    # if 原来 goto 第 5 步（key），key 现在在第 2 位
    assert after[4]["type"] == "if"
    assert after[4]["goto"] == 2
    # goto 原来指向第 1 步（find_pic），没动
    assert after[3]["type"] == "goto"
    assert after[3]["target"] == 1
    assert fixed == 1


def test_remap_handles_moving_the_target_itself():
    before = make_steps()
    after = list(before)
    moved = after.pop(0)          # 把第 1 步（find_pic）挪到末尾
    after.append(moved)
    App._remap_jump_targets(None, before, after)
    gotos = {s["type"]: s.get("goto", s.get("target")) for s in after if s["type"] in ("if", "goto")}
    # find_pic 现在在最后一位（第 6 步）
    assert gotos["goto"] == 6
    # if 挪到了第 1 位，它原本 goto 第 5 步（key），key 现在在第 4 位
    assert gotos["if"] == 4


def test_remap_noop_when_order_unchanged():
    before = make_steps()
    after = list(before)
    assert App._remap_jump_targets(None, before, after) == 0
    assert after[1]["goto"] == 5


def test_remap_ignores_bad_target():
    before = [{"id": 1, "type": "find_pic"}, {"id": 2, "type": "goto", "target": 99}]
    after = list(before)
    App._remap_jump_targets(None, before, after)
    assert after[1]["target"] == 99      # 越界的不动，别搞出新问题
