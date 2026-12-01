# -*- coding: utf-8 -*-
"""v1.6.5：拖动排序改为「只提示插入位置」的简洁拖拽。

核心诉求是"视觉不杂乱"：拖动时不再有任何元素贴着鼠标走，列表也保持静止，
只有一条青线在行与行之间的缝隙里上下跳。

这里锁两件事：
1. `_insert_line_y` 的落点换算（纯函数，能真测）；
2. 源码护栏——浮层 / 空位块 / 行内双线这几套视觉确实被删掉了，
   而"按住 4px 即拖""自动滚动""拖出取消""松手才重排"这些手感还在。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import App

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_SRC = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()


# ----------------------------------------------------------------------
# 插入线落点：必须落在行间缝隙里，不压住行内容
# ----------------------------------------------------------------------
# 三行：行高 54，pady 3 → 相邻行之间是 6px 缝隙，行顶分别在 100/160/220
TOPS = [100, 160, 220]
BOTTOMS = [154, 214, 274]
LIST_TOP, LIST_BOTTOM, LINE_H = 90, 300, 3


@pytest.mark.parametrize("at,expected", [
    (0, 97),        # 插到第 1 行之前：第 1 行上沿再往上让出线高
    (1, 157),       # 插到第 2 行之前：落在 154~160 的缝隙里
    (2, 217),       # 插到第 3 行之前
    (3, 274),       # 插到末尾：紧接最后一行下沿
    (99, 274),      # 越界按末尾处理
])
def test_insert_line_y_lands_in_gap(at, expected):
    assert App._insert_line_y(TOPS, BOTTOMS, at, LIST_TOP, LIST_BOTTOM, LINE_H) == expected


def test_insert_line_y_never_covers_row_text():
    """线始终落在行上沿之上（或最后一行下沿之下），不会压住行内文字。"""
    for at in range(len(TOPS) + 1):
        y = App._insert_line_y(TOPS, BOTTOMS, at, LIST_TOP, LIST_BOTTOM, LINE_H)
        for top, bottom in zip(TOPS, BOTTOMS):
            assert not (top < y < bottom), f"at={at} 的线 {y} 压进了行内容 {top}~{bottom}"


def test_insert_line_y_clamped_to_list():
    """拖到列表边缘时线不许跑出容器。"""
    assert App._insert_line_y([92], [146], 0, 90, 300, 3) == 90        # 上边界夹住
    assert App._insert_line_y([100], [500], 1, 90, 300, 3) == 297      # 下边界夹住


def test_insert_line_y_negative_at_safe():
    assert App._insert_line_y(TOPS, BOTTOMS, -5, LIST_TOP, LIST_BOTTOM, LINE_H) == 97


def test_insert_line_y_empty_rows_returns_top():
    assert App._insert_line_y([], [], 0, 120, 300, 3) == 120


# ----------------------------------------------------------------------
# 源码护栏：跟手视觉已移除，简洁拖拽到位
# ----------------------------------------------------------------------
@pytest.mark.parametrize("banned", [
    "_make_ghost", "_move_ghost", "_destroy_ghost", "_drag_ghost", "_drag_offset",
    "_make_placeholder", "_destroy_placeholder", "_drag_placeholder",
    "_clear_drop_mark",
])
def test_follow_mouse_visuals_removed(banned):
    """浮层与空位块必须彻底消失（留着就是死代码，也容易被误改回去）。"""
    assert banned not in APP_SRC, f"{banned} 应随 v1.6.5 一并删除"


def test_no_in_row_double_lines():
    """行内 top_line/bottom_line 已删：插入线只保留唯一一条。"""
    assert "top_line" not in APP_SRC
    assert "bottom_line" not in APP_SRC


def test_single_drag_line_window():
    """插入线窗口只有一个来源，且用强调色（青色）。"""
    assert APP_SRC.count("self._drag_line = line") == 1
    line_body = APP_SRC.split("def _ensure_drag_line", 1)[1].split("def _insert_line_y", 1)[0]
    assert "bg=ACCENT" in line_body
    assert "overrideredirect(True)" in line_body


def test_drag_line_height_matches_row_gap():
    """线高等于行间距（行 pady=3），细到不遮字。"""
    assert "DRAG_LINE_H = 3" in APP_SRC
    assert "pady=3" in APP_SRC


def test_drag_geometry_uses_computed_y():
    body = APP_SRC.split("def _update_drag_line", 1)[1].split("def _destroy_drag_line", 1)[0]
    assert "_insert_line_y(" in body
    assert "DRAG_LINE_H" in body


# ----------------------------------------------------------------------
# 手感回归：这些行为必须保留
# ----------------------------------------------------------------------
def test_drag_starts_after_4px():
    assert "DRAG_START_PX = 4" in APP_SRC


def test_release_without_move_still_selects():
    body = APP_SRC.split("def _on_step_release", 1)[1].split("def _on_step_enter", 1)[0]
    assert "_select_step(src)" in body


def test_motion_only_moves_line_not_rows():
    """拖动过程中只更新插入位置，不许重排列表。"""
    body = APP_SRC.split("def _on_step_motion", 1)[1].split("def _on_step_release", 1)[0]
    assert "_update_drop_index" in body
    for banned in ("_refresh_step_list", "_apply_drop", "pack(", "place("):
        assert banned not in body, f"拖动过程中不该出现 {banned}"


def test_reorder_only_on_release():
    """真正插入重排只发生在松手（_apply_drop 只被 _on_step_release 调用）。"""
    assert APP_SRC.count("self._apply_drop()") == 1
    body = APP_SRC.split("def _on_step_release", 1)[1].split("def _on_step_enter", 1)[0]
    assert "self._apply_drop()" in body


def test_auto_scroll_and_outside_cancel_kept():
    assert "def _update_auto_scroll" in APP_SRC
    assert "def _pointer_in_list" in APP_SRC
    body = APP_SRC.split("def _on_step_release", 1)[1].split("def _on_step_enter", 1)[0]
    assert "_pointer_in_list" in body and "顺序不变" in body


def test_cleanup_destroys_line_and_state():
    body = APP_SRC.split("def _cleanup_drag", 1)[1].split("def _remap_jump_targets", 1)[0]
    assert "_destroy_drag_line" in body
    assert "_stop_auto_scroll" in body
    assert "self._drag_active = False" in body
