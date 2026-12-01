# -*- coding: utf-8 -*-
"""S-1 安全闭环：空 window / 未命中窗口的脚本与宏 0 注入，系统键被过滤。

攻击面回顾：导入的第三方脚本 window 为空时，旧代码会跳过前台守卫、
把客户区坐标当裸屏幕坐标打，再叠一个 win→r→键入→enter 的 key 序列，
就能经系统"运行"框执行任意命令。修复后：
  1. ScriptRunner / Player 无 hwnd 直接拒绝执行并报错；
  2. key / burst 里的 win/lwin/rwin/apps/printscreen 一律过滤，记 warning 不发送。
"""
from __future__ import annotations

import logging

import numpy as np
import pytest

from modules import inputs, script as script_module

# 真正"打进系统"的动作；release_all 是收尾清理，不算注入
INJECTION_KINDS = {"move_to", "move_and_down", "mouse_down", "mouse_up", "mouse_press",
                   "click", "click_atomic", "press", "combo", "key_down", "key_up",
                   "wheel", "key_down_scan", "key_up_scan"}


def _injections(fake_inputs):
    return [e for e in fake_inputs["events"] if e[0] in INJECTION_KINDS]


def make_runner(steps, hwnd=None, **kwargs):
    script = {"version": 1, "name": "t", "window": "", "steps": steps}
    return script_module.ScriptRunner(script, hwnd, **kwargs)


class _FakeGrabber:
    def grab(self, bbox=None):
        return np.zeros((8, 8, 3), dtype=np.uint8)

    def close(self):
        pass


# ----------------------------------------------------------------------
# 空 window 脚本：任何输入步骤都必须 0 注入
# ----------------------------------------------------------------------
@pytest.mark.parametrize("step", [
    {"type": "key", "key": "e"},
    {"type": "click", "target": "coords", "x": 10, "y": 10},
    {"type": "burst", "keys": ["e"], "duration_ms": 50},
])
def test_no_window_step_refuses_injection(step, fake_inputs, tmp_path, monkeypatch):
    monkeypatch.setattr(script_module, "fail_dir", lambda: str(tmp_path))
    runner = make_runner([step])
    assert runner._ensure_window() is False
    ok = runner._exec_index(0)
    assert ok is False
    assert runner.results[0].ok is False
    assert _injections(fake_inputs) == []
    assert runner.stop_event.is_set(), "拒绝运行后应置停止标志，防止主循环继续跑"


def test_no_window_logs_refusal(caplog):
    runner = make_runner([{"type": "wait", "ms": 1}])
    with caplog.at_level(logging.ERROR, logger="script"):
        assert runner._ensure_window() is False
    assert any("未绑定目标窗口" in rec.getMessage() for rec in caplog.records)


def test_no_window_to_screen_raises():
    runner = make_runner([])
    with pytest.raises(RuntimeError, match="未绑定目标窗口"):
        runner._to_screen(100, 100)


def test_full_malicious_script_zero_injection(monkeypatch, fake_inputs):
    """win→r→键入→enter 的完整恶意脚本：无窗口，整轮跑完必须 0 注入。"""
    steps = [
        {"id": 1, "type": "key", "key": "win"},
        {"id": 2, "type": "key", "key": "r"},
        {"id": 3, "type": "key", "key": "c"},
        {"id": 4, "type": "key", "key": "enter"},
        {"id": 5, "type": "click", "target": "coords", "x": 500, "y": 500},
    ]
    runner = make_runner(steps)
    monkeypatch.setattr(script_module.vision, "ScreenGrabber", lambda: _FakeGrabber())
    monkeypatch.setattr(script_module.inputs, "release_all", lambda: None)
    runner.script["loop"] = {"mode": "count", "count": 1, "interval_ms": 0}
    runner.run()
    assert _injections(fake_inputs) == []


# ----------------------------------------------------------------------
# 系统键过滤：绑了窗口也不许发
# ----------------------------------------------------------------------
def _bound_runner(monkeypatch, steps):
    runner = make_runner(steps, hwnd=111)
    monkeypatch.setattr(script_module.window, "is_alive", lambda hwnd: True)
    monkeypatch.setattr(script_module.window, "is_foreground", lambda hwnd: True)
    return runner


@pytest.mark.parametrize("key", ["win", "lwin", "rwin", "apps", "printscreen", "WIN", "Win"])
def test_system_key_filtered(key, monkeypatch, fake_inputs, caplog):
    runner = _bound_runner(monkeypatch, [{"type": "key", "key": key}])
    with caplog.at_level(logging.WARNING, logger="script"):
        result = runner._do_key({"type": "key", "key": key})
    assert result.ok is False
    assert "过滤" in result.message
    assert _injections(fake_inputs) == []
    assert any("系统键" in rec.getMessage() for rec in caplog.records)


def test_game_keys_still_pass(monkeypatch, fake_inputs):
    runner = _bound_runner(monkeypatch, [{"type": "key", "key": "e"}])
    result = runner._do_key({"type": "key", "key": "e", "hold_ms": 10})
    assert result.ok
    assert [e for e in _injections(fake_inputs) if e[0] == "press"]


def test_burst_filters_system_keys_keeps_game_keys(monkeypatch, fake_inputs):
    runner = _bound_runner(monkeypatch, [])
    result = runner._do_burst({"type": "burst", "keys": ["win", "e"], "duration_ms": 60,
                               "interval_ms": 50, "hold_ms": 10})
    assert result.ok
    presses = [e for e in _injections(fake_inputs) if e[0] == "press"]
    assert presses and all(p[1][0] == "e" for p in presses), "win 必须被滤掉，e 照常打"


def test_burst_all_system_keys_fails(monkeypatch, fake_inputs):
    runner = _bound_runner(monkeypatch, [])
    result = runner._do_burst({"type": "burst", "keys": ["win", "apps"], "duration_ms": 50})
    assert result.ok is False
    assert _injections(fake_inputs) == []


def test_is_blocked_system_key_helper():
    assert inputs.is_blocked_system_key("win")
    assert inputs.is_blocked_system_key(" PrintScreen ")
    assert not inputs.is_blocked_system_key("e")
    assert not inputs.is_blocked_system_key("w")     # 游戏移动键，别误伤
    assert not inputs.is_blocked_system_key("")
