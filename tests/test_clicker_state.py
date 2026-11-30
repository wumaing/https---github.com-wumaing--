# -*- coding: utf-8 -*-
"""连点器的状态机：到次数停、到时长停、手动停、长按不松手。

不测时序精度（那要靠性能脚本），只测"状态对不对、事件序列对不对"。
"""
from __future__ import annotations

import time

import pytest

from modules import clicker as clicker_module
from modules.clicker import Clicker

BASE = {
    "mode": "click", "button": "left", "interval_ms": 10, "press_ms": 1,
    "hold_ms": 0, "start_delay_ms": 0, "require_foreground": False, "hwnd": None,
}


def _wait_done(ck: Clicker, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while ck.running and time.time() < deadline:
        time.sleep(0.005)
    return not ck.running


def test_repeat_reaches_limit_and_stops(fake_inputs):
    ck = Clicker()
    ck.start(dict(BASE, repeat=2, max_seconds=0))
    assert _wait_done(ck), "连点没有在 3 秒内停下"
    assert ck.stats["stop_reason"] == "repeat"
    assert ck.stats["count"] == 2


def test_max_seconds_stops(fake_inputs):
    ck = Clicker()
    ck.start(dict(BASE, repeat=0, max_seconds=0.2))
    assert _wait_done(ck)
    assert ck.stats["stop_reason"] == "timeout"
    assert ck.stats["count"] > 0


def test_manual_stop_sets_reason(fake_inputs):
    ck = Clicker()
    ck.start(dict(BASE, repeat=0, max_seconds=0))
    time.sleep(0.05)
    ck.stop()
    assert _wait_done(ck)
    assert ck.stats["stop_reason"] == "manual"


def test_press_hold_holds_until_max_seconds(fake_inputs):
    ck = Clicker()
    ck.start(dict(BASE, mode="press_hold", max_seconds=0.2))
    assert _wait_done(ck)
    assert ck.stats["stop_reason"] == "timeout"
    names = [e[0] for e in fake_inputs["events"]]
    # 长按 = 按下一次，不是连点
    assert names.count("mouse_down") == 1
    assert names.count("mouse_up") >= 1


def test_click_mode_alternates_down_up(fake_inputs):
    ck = Clicker()
    ck.start(dict(BASE, repeat=3, max_seconds=0))
    assert _wait_done(ck)
    names = [e[0] for e in fake_inputs["events"]]
    assert names.count("mouse_down") == 3
    assert names.count("mouse_up") >= 3


def test_stop_is_idempotent(fake_inputs):
    ck = Clicker()
    ck.start(dict(BASE, repeat=0, max_seconds=0))
    time.sleep(0.03)
    ck.stop()
    ck.stop()
    assert _wait_done(ck)
    assert ck.stats["stop_reason"] == "manual"


def test_interval_is_clamped_to_minimum(fake_inputs):
    """间隔小于 5ms 会被抬到 5ms，防止把 CPU 打满。"""
    ck = Clicker()
    ck.start(dict(BASE, interval_ms=0, press_ms=1, repeat=2, max_seconds=0))
    assert _wait_done(ck)
    elapsed = time.time() - ck.stats["started_at"]
    assert elapsed >= 0.005 * 1       # 至少跑过一个间隔
