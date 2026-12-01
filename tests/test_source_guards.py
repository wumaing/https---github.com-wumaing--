# -*- coding: utf-8 -*-
"""源码级护栏：有些约定靠单元测试很难测，但用几行文本断言就能钉住。

这些不是"检查代码好不好看"，而是钉住几个曾经真的出过问题的约定：
  - 钩子线程里调 Tk 会卡死
  - 配置里有开关但代码里根本没人读（"界面有开关但不生效"）
"""
from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "app.py").read_text(encoding="utf-8")

# 默认配置里已经确认没有消费端的键。留着只是为了让老 config.json 能读，
# 要么下一批把它们实现，要么从这里删掉并同步删掉默认值。
KNOWN_UNUSED_KEYS: set[str] = set()


def _all_py_sources() -> dict[str, str]:
    files = {}
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(("tests/", "logs/", "build/")):
            continue
        files[rel] = path.read_text(encoding="utf-8", errors="replace")
    return files


# ---------------------------------------------------------------------------
# 线程安全
# ---------------------------------------------------------------------------
def test_hotkey_callback_does_not_touch_tk():
    """keyboard 的钩子跑在自己的线程里，回调里调 self.after 会让界面卡死。

    不做固定串匹配（self.after(0, fn) 改成 self._fn 就漏报），改为结构级检查：
    所有 keyboard.add_hotkey 注册行的回调里只允许往 ui_events 队列塞事件，
    不允许出现 self.after / Tk 控件调用。
    """
    import re
    lines = [ln for ln in APP.splitlines()
             if "keyboard.add_hotkey(" in ln and "unhook" not in ln]
    assert lines, "没找到热键注册代码"
    for ln in lines:
        assert "self.after" not in ln, f"热键回调里直接碰 Tk：{ln.strip()}"
        # 回调必须是 lambda ...: self.ui_events.put(...) 形式
        assert re.search(r"lambda[^:]*:\s*self\.ui_events\.put\(", ln), \
            f"热键回调没有走 ui_events 队列：{ln.strip()}"


def test_hotkey_callback_goes_through_queue():
    lines = [ln for ln in APP.splitlines()
             if "keyboard.add_hotkey(" in ln and "unhook" not in ln]
    assert lines, "没找到热键注册代码"
    for ln in lines:
        assert "ui_events.put" in ln, f"热键回调没有走队列：{ln.strip()}"


def test_hotkey_events_have_a_dispatcher():
    assert "def _dispatch_hotkey" in APP
    assert '"hotkey"' in APP


# ---------------------------------------------------------------------------
# 关闭清理
# ---------------------------------------------------------------------------
def test_close_button_runs_cleanup():
    assert 'protocol("WM_DELETE_WINDOW"' in APP
    assert "def _on_close" in APP


def test_on_close_releases_inputs():
    body = APP.split("def _on_close", 1)[1].split("\n    def ", 1)[0]
    assert "release_all" in body, "关窗口前必须松开鼠标键盘，否则按键会卡住"
    assert "_stop_all_backend" in body


# ---------------------------------------------------------------------------
# 配置项必须有消费端
# ---------------------------------------------------------------------------
def test_every_config_key_is_consumed():
    from modules.config import DEFAULT_CONFIG

    sources = _all_py_sources()
    consumed = {name: text for name, text in sources.items()
                if name not in ("modules/config.py",)}
    dead = []
    for key in DEFAULT_CONFIG:
        hits = sum(text.count(f'"{key}"') + text.count(f"'{key}'")
                   for text in consumed.values())
        if hits == 0 and key not in KNOWN_UNUSED_KEYS:
            dead.append(key)
    assert not dead, "以下配置项没有任何消费端（界面开关不会生效）：" + "，".join(dead)


def test_nested_config_keys_are_consumed():
    from modules.config import DEFAULT_CONFIG

    sources = _all_py_sources()
    consumed = {name: text for name, text in sources.items()
                if name not in ("modules/config.py",)}
    dead = []
    for section, values in DEFAULT_CONFIG.items():
        if not isinstance(values, dict):
            continue
        for key in values:
            if key in ("title", "client_w", "client_h"):
                continue          # 这几个由 window / macro 模块按字典取值，不做字面量比较
            hits = sum(text.count(f'"{key}"') + text.count(f"'{key}'")
                       for text in consumed.values())
            if hits == 0 and key not in KNOWN_UNUSED_KEYS:
                dead.append(f"{section}.{key}")
    assert not dead, "以下配置项没有任何消费端：" + "，".join(dead)
