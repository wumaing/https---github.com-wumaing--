# -*- coding: utf-8 -*-
"""图色脚本的数据层：步骤 id、默认字段、摘要文案。"""
from __future__ import annotations

import pytest

from modules import script as script_module


def test_new_id_empty():
    assert script_module._new_id([]) == 1


@pytest.mark.parametrize("ids,expected", [
    ([1, 2, 3], 4),
    ([5, 1, 9], 10),
    ([{"id": 0}], 1),
    ([{}, {"id": 2}], 3),
])
def test_new_id_max_plus_one(ids, expected):
    steps = [{"id": i} if isinstance(i, int) else i for i in ids]
    assert script_module._new_id(steps) == expected


@pytest.mark.parametrize("kind,required", [
    ("find_pic", {"templates", "roi", "threshold", "scales", "timeout_ms"}),
    ("find_color", {"colors", "tolerance", "mode", "min_ratio", "roi"}),
    ("click", {"target", "x", "y", "button", "hold_ms",
               "anchor_x", "anchor_y", "dx_pct", "dy_pct", "dx_px", "dy_px"}),
    ("key", {"key", "hold_ms", "repeat", "interval_ms"}),
    ("burst", {"keys", "duration_ms", "interval_ms", "hold_ms"}),
    ("wait", {"mode", "ms", "stable_ms", "timeout_ms", "diff"}),
    ("if", {"cond", "goto"}),
    ("goto", {"target"}),
    ("branch", {"timeout_ms", "cases", "else_goto"}),
])
def test_default_step_has_required_fields(kind, required):
    step = script_module.default_step(kind)
    assert step["type"] == kind
    assert required.issubset(step.keys())
    assert step["on_fail"] == "skip"
    assert step["retry"] == 2


def test_default_step_unknown_kind_is_minimal():
    step = script_module.default_step("whatever")
    assert step["type"] == "whatever"
    assert set(step) == {"id", "type", "on_fail", "retry"}


def test_default_step_increments_id():
    steps = [script_module.default_step("click")]
    assert script_module.default_step("click", steps)["id"] == steps[0]["id"] + 1


def test_step_summary_find_pic():
    step = {"type": "find_pic", "templates": ["templates/a.png"], "roi": [0, 0, 10, 10],
            "threshold": 0.9}
    text = script_module.step_summary(step)
    assert "a.png" in text and "0.90" in text and "ROI" in text


def test_step_summary_find_pic_missing_template():
    assert "未选模板" in script_module.step_summary({"type": "find_pic"})


def test_step_summary_click_last_match():
    text = script_module.step_summary({"type": "click", "target": "last_match"})
    assert "上一步命中点" in text


def test_step_summary_click_coords():
    text = script_module.step_summary({"type": "click", "target": "coords", "x": 10, "y": 20})
    assert "(10, 20)" in text


def test_step_summary_wait_modes():
    assert "固定等待" in script_module.step_summary({"type": "wait", "mode": "fixed"})
    assert "等画面稳定" in script_module.step_summary({"type": "wait", "mode": "stable"})


def test_step_summary_unknown_kind():
    assert script_module.step_summary({"type": ""}) == "未知"
