# -*- coding: utf-8 -*-
"""v1.6.4：查看保存路径的省略显示、无条件跳转的目标校验与越界告警。

拖动排序是 v1.6.2 的既有能力（tests/test_drag_sort.py 覆盖落点换算与跳转重映射），
这一版只回归、不重写，所以这里不重复测。
"""
from __future__ import annotations

import logging
import os

import pytest

from modules import script as script_module


def make_runner(steps=None, **kwargs):
    script = {"version": 1, "name": "t", "steps": steps or []}
    return script_module.ScriptRunner(script, None, **kwargs)


# ----------------------------------------------------------------------
# 路径省略
# ----------------------------------------------------------------------
def test_elide_keeps_short_path():
    path = os.path.join("D:\\", "huihua", "game_auto", "scripts", "漫威争锋_血猎循环刷.json")
    assert script_module.elide_path(path) == path


def test_elide_middle_of_long_path():
    path = "D:\\huihua\\game_auto\\logs\\fail\\20261201-120000_step01_abc.txt"
    shown = script_module.elide_path(path, max_len=52)
    assert len(shown) <= 52
    assert "…" in shown
    assert shown.startswith("D:\\huihua")
    assert shown.endswith(os.sep + "20261201-120000_step01_abc.txt")
    assert "game_auto" not in shown          # 中间层级被省掉


def test_elide_without_enough_parts_still_bounded():
    shown = script_module.elide_path("x" * 200, max_len=40)
    assert len(shown) <= 40
    assert shown.startswith("xxx") and shown.endswith("xxx")


def test_elide_empty_is_empty():
    assert script_module.elide_path("") == ""
    assert script_module.elide_path(None) == ""


# ----------------------------------------------------------------------
# 跳转目标校验（界面标红用）
# ----------------------------------------------------------------------
@pytest.mark.parametrize("step,total,expect_warn", [
    ({"type": "goto", "target": 1}, 20, False),
    ({"type": "goto", "target": 20}, 20, False),
    ({"type": "goto", "target": 21}, 20, True),
    ({"type": "goto", "target": 0}, 20, True),
    ({"type": "goto", "target": "abc"}, 20, True),
    ({"type": "if", "goto": 3}, 20, False),
    ({"type": "if", "goto": 99}, 20, True),
    ({"type": "click"}, 20, False),
])
def test_jump_target_warning(step, total, expect_warn):
    warning = script_module.jump_target_warning(step, total)
    assert bool(warning) is expect_warn
    if expect_warn:
        assert "不存在" in warning or "不是数字" in warning


def test_jump_target_warning_empty_script_quiet():
    assert script_module.jump_target_warning({"type": "goto", "target": 3}, 0) == ""


# ----------------------------------------------------------------------
# 无条件跳转：越界不跳 + 警告日志（v1.6.4 行为变化）
# ----------------------------------------------------------------------
def test_goto_valid_sets_jump():
    runner = make_runner([{"type": "goto", "target": 2}, {"type": "wait"}])
    runner.current = 0
    result = runner._do_goto({"type": "goto", "target": 2})
    assert result.ok and result.message == "跳到第 2 步"
    assert runner._last_goto_used is True
    assert runner._goto_index == 1


def test_goto_out_of_range_does_not_jump_and_warns(caplog):
    runner = make_runner([{"type": "goto", "target": 9}, {"type": "wait"}])
    runner.current = 0
    with caplog.at_level(logging.WARNING, logger=script_module.logger.name):
        result = runner._do_goto({"type": "goto", "target": 9})
    assert result.ok
    assert "不跳转" in result.message
    assert runner._last_goto_used is False       # 主循环因此继续走下一步
    assert any("不合法" in rec.getMessage() for rec in caplog.records)


def test_goto_zero_and_bad_type_are_quiet_warnings():
    runner = make_runner([{"type": "wait"}])
    runner.current = 0
    assert runner._do_goto({"type": "goto", "target": 0}).ok
    assert runner._last_goto_used is False
    assert runner._do_goto({"type": "goto", "target": "x"}).ok
    assert runner._last_goto_used is False


def test_goto_step_roundtrip_keeps_target(tmp_path):
    """保存 / 读取走既有格式，target 不许丢。"""
    step = script_module.default_step("goto", [])
    step["target"] = 3
    script = {"version": 1, "name": "t", "steps": [step, {"type": "wait", "ms": 10}, {"type": "wait"}]}
    path = os.path.join(str(tmp_path), "s.json")
    script_module.save_script(script, path)
    loaded = script_module.load_script(path)
    assert loaded["steps"][0]["type"] == "goto"
    assert loaded["steps"][0]["target"] == step["target"]
