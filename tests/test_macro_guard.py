# -*- coding: utf-8 -*-
"""回放的前台守卫：窗口跑了就一个键都不许注入。

这是整套整改里最重要的一条断言。宏回放是无差别注入，用户 alt+tab 去看攻略的
那一秒，如果还在打 F 和左键，那些输入会全落在别的窗口上。
"""
from __future__ import annotations

import time

import pytest

from modules import macro as macro_module

MACRO = {
    "name": "守卫测试",
    "window": {"title": "Game", "client_w": 1920, "client_h": 1080},
    "events": [
        {"t": 0, "type": "mouse_down", "x": 100, "y": 100, "button": "left"},
        {"t": 5, "type": "mouse_up", "x": 100, "y": 100, "button": "left"},
        {"t": 10, "type": "key_down", "scan": 30, "extended": False},
        {"t": 15, "type": "key_up", "scan": 30, "extended": False},
    ],
}

# 真正"打进系统"的动作；release_all 是收尾清理，不算注入
INJECTION_KINDS = {"move_to", "move_and_down", "mouse_down", "mouse_up",
                   "wheel", "key_down_scan", "key_up_scan"}


def _injections(fake_inputs):
    return [e for e in fake_inputs["events"] if e[0] in INJECTION_KINDS]


@pytest.fixture
def window_found(monkeypatch):
    monkeypatch.setattr(macro_module.window, "find_window", lambda title: 111)
    monkeypatch.setattr(macro_module.window, "get_client_size", lambda hwnd: (1920, 1080))
    return monkeypatch


def _player(macro=None, **kwargs):
    kwargs.setdefault("on_window_lost", "pause")
    kwargs.setdefault("repeat", 1)          # 只跑一轮，否则永远在循环
    return macro_module.Player(dict(macro or MACRO), **kwargs)


def _run_briefly(player, seconds=0.5):
    player.start()
    player.join(timeout=seconds + 2)
    if player.is_alive():
        player.stop()
        player.join(timeout=3)
    return player


def test_window_lost_injects_nothing(window_found, fake_inputs):
    window_found.setattr(macro_module.window, "is_foreground", lambda hwnd: False)
    player = _player()
    player.start()
    time.sleep(0.4)
    assert _injections(fake_inputs) == [], "窗口不在前台时发生了注入"
    assert player.events_done == 0
    player.stop()
    player.join(timeout=3)


def test_window_lost_pause_keeps_waiting(window_found, fake_inputs):
    window_found.setattr(macro_module.window, "is_foreground", lambda hwnd: False)
    player = _player()
    player.start()
    time.sleep(0.5)
    assert player.is_alive(), "pause 模式下不该自己退出，应该原地等"
    player.stop()
    player.join(timeout=3)


def test_continue_mode_ignores_foreground(window_found, fake_inputs):
    window_found.setattr(macro_module.window, "is_foreground", lambda hwnd: False)
    player = _run_briefly(_player(on_window_lost="continue"))
    assert player.events_done == 4
    assert len(_injections(fake_inputs)) >= 4


def test_foreground_present_injects(window_found, fake_inputs):
    window_found.setattr(macro_module.window, "is_foreground", lambda hwnd: True)
    player = _run_briefly(_player())
    assert player.events_done == 4
    names = [e[0] for e in _injections(fake_inputs)]
    assert names == ["move_and_down", "mouse_up", "key_down_scan", "key_up_scan"]


def test_window_back_resumes(window_found, fake_inputs):
    """窗口先丢后回来，应该接着打而不是直接放弃。"""
    state = {"fg": False}
    window_found.setattr(macro_module.window, "is_foreground", lambda hwnd: state["fg"])
    player = _player()
    player.start()
    time.sleep(0.3)
    assert player.events_done == 0
    state["fg"] = True
    player.join(timeout=3)
    assert player.events_done == 4


def test_stop_breaks_foreground_wait(window_found, fake_inputs):
    """等窗口的时候按急停，必须马上退出，不能傻等。"""
    window_found.setattr(macro_module.window, "is_foreground", lambda hwnd: False)
    player = _player()
    player.start()
    time.sleep(0.2)
    started = time.perf_counter()
    player.stop()
    player.join(timeout=3)
    assert not player.is_alive()
    assert time.perf_counter() - started < 2.0


def test_no_window_refuses_and_injects_nothing(window_found, fake_inputs):
    """宏没记窗口标题：拒绝回放并报错，0 注入（旧行为是绕过前台守卫照打，已封死）。"""
    window_found.setattr(macro_module.window, "find_window", lambda title: None)
    window_found.setattr(macro_module.window, "is_foreground", lambda hwnd: False)
    player = _run_briefly(_player(dict(MACRO, window={})))
    assert player.events_done == 0
    assert _injections(fake_inputs) == []


def test_window_not_found_refuses_and_injects_nothing(window_found, fake_inputs):
    """宏记了窗口标题但当前找不到（window="cmd" 之类）：同样拒绝回放，0 注入。"""
    window_found.setattr(macro_module.window, "find_window", lambda title: None)
    player = _run_briefly(_player())
    assert player.events_done == 0
    assert _injections(fake_inputs) == []
