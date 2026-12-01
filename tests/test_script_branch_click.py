# -*- coding: utf-8 -*-
"""v1.6.3：点击偏移、多分支步骤、失败现场快照。

这三样都是"识别失败之后"的事，所以测试重点不是算法，而是：
1. 默认值必须让老脚本一点都不变（anchor 0.5/0.5 + 偏移 0 == 以前的中心点）；
2. 分支跳转只改 _goto_index，不自己改流程；
3. 快照不能因为没窗口、没截图就把线程带崩。
"""
from __future__ import annotations

import json

import numpy as np
import pytest

from modules import script as script_module


def make_runner(steps=None, **kwargs):
    script = {"version": 1, "name": "t", "steps": steps or []}
    return script_module.ScriptRunner(script, None, **kwargs)


def make_bound_runner(monkeypatch, steps=None):
    """绑了窗口的 runner：S-1 之后无 hwnd 一律拒绝执行，点击/按键测试必须有靶子。"""
    runner = make_runner(steps)
    runner.hwnd = 111
    monkeypatch.setattr(script_module.window, "is_alive", lambda hwnd: True)
    monkeypatch.setattr(script_module.window, "is_foreground", lambda hwnd: True)
    monkeypatch.setattr(script_module.window, "client_to_screen", lambda hwnd, x, y: (x, y))
    return runner


# ----------------------------------------------------------------------
# 点击偏移
# ----------------------------------------------------------------------
@pytest.mark.parametrize("step,expected", [
    ({}, (100, 50)),                                        # 默认 = 框中心，老行为
    ({"anchor_x": 0, "anchor_y": 0}, (80, 40)),             # 左上角
    ({"anchor_x": 1, "anchor_y": 1}, (120, 60)),            # 右下角
    ({"anchor_x": 0.5, "anchor_y": 0.5, "dx_pct": 0.25}, (110, 50)),
    ({"dx_px": -10, "dy_px": 6}, (90, 56)),
])
def test_resolve_click_point(step, expected):
    runner = make_runner()
    runner.last_match = {"cx": 100, "cy": 50, "w": 40, "h": 20, "score": 0.9, "template": "a.png"}
    assert runner._resolve_click_point(step) == expected


def test_resolve_click_point_no_match_is_origin():
    assert make_runner()._resolve_click_point({}) == (0, 0)


def test_click_uses_offset_and_keeps_move(fake_inputs, monkeypatch):
    runner = make_bound_runner(monkeypatch)
    runner.last_match = {"cx": 100, "cy": 50, "w": 40, "h": 20, "score": 0.9, "template": "a.png"}
    result = runner._do_click({"type": "click", "target": "last_match",
                               "anchor_x": 0.0, "anchor_y": 1.0, "hold_ms": 20})
    assert result.ok
    assert result.cx == 80 and result.cy == 60
    moved = [e for e in fake_inputs["events"] if e[0] == "move_to"]
    assert moved and moved[0][1] == (80, 60)


def test_click_coords_ignores_anchor(fake_inputs, monkeypatch):
    runner = make_bound_runner(monkeypatch)
    runner.last_match = {"cx": 100, "cy": 50, "w": 40, "h": 20, "score": 0.9, "template": "a.png"}
    result = runner._do_click({"type": "click", "target": "coords", "x": 7, "y": 9,
                               "anchor_x": 0.0, "anchor_y": 0.0, "hold_ms": 20})
    assert (result.cx, result.cy) == (7, 9)


# ----------------------------------------------------------------------
# 多分支
# ----------------------------------------------------------------------
def test_default_step_branch_fields():
    step = script_module.default_step("branch")
    assert step["type"] == "branch"
    assert isinstance(step["cases"], list) and step["cases"]
    assert {"timeout_ms", "else_goto", "cases"}.issubset(step)


def test_step_summary_branch():
    step = {"type": "branch", "else_goto": 99, "cases": [
        {"templates": ["templates/a.png"], "goto": 3},
        {"templates": ["templates/b.png"], "goto": 4},
    ]}
    text = script_module.step_summary(step)
    assert "a.png" in text and "→3" in text and "99" in text


def test_branch_no_cases_fails():
    runner = make_runner()
    assert runner._do_branch({"type": "branch", "cases": []}).ok is False


def patch_match(runner, monkeypatch, scores):
    """把 _match_templates 换成"查表给分"，不碰截图。"""
    monkeypatch.setattr(runner, "_ensure_window", lambda: True)

    def fake(step):
        best = None
        for path in step.get("templates") or []:
            score = scores.get(path)
            if score is None:
                continue
            cand = (10, 20, 50, 30, score, path)
            if best is None or cand[4] > best[4]:
                best = cand
        return best, None

    monkeypatch.setattr(runner, "_match_templates", fake)


def test_branch_hit_sets_goto(monkeypatch):
    runner = make_runner()
    patch_match(runner, monkeypatch, {"templates/a.png": 0.95})
    step = {"type": "branch", "timeout_ms": 50, "else_goto": 20, "cases": [
        {"templates": ["templates/miss.png"], "goto": 3},
        {"templates": ["templates/a.png"], "goto": 5, "threshold": 0.9},
    ]}
    result = runner._do_branch(step)
    assert result.ok
    assert runner._goto_index == 4 and runner._last_goto_used
    assert runner.last_match["template"] == "templates/a.png"


def test_branch_all_miss_goes_else(monkeypatch):
    runner = make_runner()
    patch_match(runner, monkeypatch, {"templates/a.png": 0.5})
    step = {"type": "branch", "timeout_ms": 0, "else_goto": 7,
            "cases": [{"templates": ["templates/a.png"], "goto": 3, "threshold": 0.9}]}
    result = runner._do_branch(step)
    assert result.ok
    assert runner._goto_index == 6
    assert "超时" in result.message


def test_branch_else_zero_returns_failure(monkeypatch):
    runner = make_runner()
    patch_match(runner, monkeypatch, {})
    step = {"type": "branch", "timeout_ms": 0, "else_goto": 0,
            "cases": [{"templates": ["templates/a.png"], "goto": 3}]}
    assert runner._do_branch(step).ok is False


def test_branch_stop_breaks(monkeypatch):
    runner = make_runner()
    patch_match(runner, monkeypatch, {})
    runner.stop_event.set()
    assert runner._do_branch({"type": "branch", "cases": [{"templates": ["a.png"], "goto": 1}]}).ok is False


# ----------------------------------------------------------------------
# 失败现场快照
# ----------------------------------------------------------------------
def test_slug_keeps_readable_and_safe():
    assert script_module._slug("未命中：a/b") == "未命中_a_b"
    assert "/" not in script_module._slug("a/b\\c:d*e")
    assert len(script_module._slug("字" * 100)) <= 24


def test_snapshot_writes_png_and_json(tmp_path, monkeypatch):
    runner = make_runner()
    monkeypatch.setattr(script_module, "fail_dir", lambda: str(tmp_path))
    shot = np.zeros((48, 64, 3), dtype=np.uint8)
    monkeypatch.setattr(runner, "_grab_client", lambda roi: (shot, 0, 0, roi))
    result = script_module.StepResult(ok=False, score=0.61, cx=12, cy=34, message="未命中")
    runner._snapshot_failure(0, {"type": "find_pic", "threshold": 0.88,
                                "templates": ["templates/a.png"], "roi": None}, result)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert any(n.endswith(".png") for n in files) and any(n.endswith(".json") for n in files)
    meta = json.loads(next(p for p in tmp_path.iterdir() if p.suffix == ".json").read_text(encoding="utf-8"))
    assert meta["step"] == 1 and meta["score"] == 0.61 and meta["capture_size"] == [64, 48]
    assert result.extra["snapshot"].endswith(".png")


def test_snapshot_gives_up_without_image(tmp_path, monkeypatch):
    runner = make_runner()
    monkeypatch.setattr(script_module, "fail_dir", lambda: str(tmp_path))
    monkeypatch.setattr(runner, "_grab_client", lambda roi: (None, 0, 0, roi))

    class Dead:
        def grab(self, bbox=None):
            raise RuntimeError("no screen")

    runner._grabber = Dead()
    runner._snapshot_failure(0, {"type": "find_pic"}, script_module.StepResult(ok=False, message="x"))
    assert list(tmp_path.iterdir()) == []


def test_snapshot_capped(monkeypatch, tmp_path):
    runner = make_runner()
    monkeypatch.setattr(script_module, "fail_dir", lambda: str(tmp_path))
    monkeypatch.setattr(runner, "_grab_client",
                        lambda roi: (np.zeros((8, 8, 3), dtype=np.uint8), 0, 0, roi))
    runner._fail_shots = script_module.MAX_FAIL_SHOTS
    runner._snapshot_failure(0, {"type": "find_pic"}, script_module.StepResult(ok=False, message="x"))
    assert list(tmp_path.iterdir()) == []


def test_snapshot_dedupes_same_reason(monkeypatch, tmp_path):
    """同一轮里同一个原因失败多次，只留一张，不然循环脚本能刷几十张一样的。"""
    runner = make_runner()
    monkeypatch.setattr(script_module, "fail_dir", lambda: str(tmp_path))
    monkeypatch.setattr(runner, "_grab_client",
                        lambda roi: (np.zeros((8, 8, 3), dtype=np.uint8), 0, 0, roi))
    step = {"type": "find_pic"}
    for _ in range(3):
        runner._snapshot_failure(0, step, script_module.StepResult(ok=False, message="未命中"))
    assert len(list(tmp_path.glob("*.png"))) == 1


def test_snapshot_shrinks_wide_shot(monkeypatch, tmp_path):
    """2560 宽的客户区不要整张存，缩到 1280 以内。"""
    runner = make_runner()
    monkeypatch.setattr(script_module, "fail_dir", lambda: str(tmp_path))
    shot = np.zeros((720, 2560, 3), dtype=np.uint8)
    monkeypatch.setattr(runner, "_grab_client", lambda roi: (shot, 0, 0, roi))
    runner._snapshot_failure(0, {"type": "find_pic"}, script_module.StepResult(ok=False, message="未命中"))
    meta = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert meta["capture_size"] == [1280, 360]


@pytest.mark.parametrize("steps,index,expected", [
    # 找不到图 + 紧跟条件跳转 = 探测，不算失败
    ([{"type": "find_pic", "on_fail": "skip"}, {"type": "if"}], 0, False),
    # 找不到图但后面是点击，就是真失败
    ([{"type": "find_pic", "on_fail": "skip"}, {"type": "click"}], 0, True),
    # 重试/暂停本身就说明"这一步必须成"
    ([{"type": "find_pic", "on_fail": "retry"}, {"type": "if"}], 0, True),
    ([{"type": "find_pic", "on_fail": "pause"}, {"type": "if"}], 0, True),
    # 最后一步没有下一步，按失败算
    ([{"type": "key", "on_fail": "skip"}], 0, True),
    # 显式开关优先
    ([{"type": "find_pic", "on_fail": "skip", "snapshot": "off"}, {"type": "if"}], 0, False),
    ([{"type": "find_pic", "on_fail": "skip", "snapshot": "always"}, {"type": "if"}], 0, True),
    ([{"type": "find_pic", "on_fail": "skip", "snapshot": False}, {"type": "click"}], 0, False),
])
def test_should_snapshot(steps, index, expected):
    assert make_runner(steps)._should_snapshot(index, steps[index]) is expected


def test_latest_fail_snapshot_picks_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(script_module, "fail_dir", lambda: str(tmp_path))
    assert script_module.latest_fail_snapshot() is None
    (tmp_path / "a.png").write_bytes(b"1")
    (tmp_path / "b.png").write_bytes(b"2")
    (tmp_path / "c.json").write_text("{}", encoding="utf-8")
    assert script_module.latest_fail_snapshot().endswith(".png")


def test_exec_index_snapshots_final_failure(monkeypatch):
    runner = make_runner([{"id": 1, "type": "find_pic", "on_fail": "skip"}])
    monkeypatch.setattr(runner, "_do_find_pic",
                        lambda step: script_module.StepResult(ok=False, message="未命中"))
    shots = []
    monkeypatch.setattr(runner, "_snapshot_failure", lambda i, s, r: shots.append(i))
    assert runner._exec_index(0) is False
    assert shots == [0]


def test_exec_index_no_snapshot_when_retry_succeeds(monkeypatch):
    calls = {"n": 0}

    def flaky(step):
        calls["n"] += 1
        return script_module.StepResult(ok=calls["n"] > 1, message="x")

    runner = make_runner([{"id": 1, "type": "find_pic", "on_fail": "retry", "retry": 2}])
    monkeypatch.setattr(runner, "_do_find_pic", flaky)
    monkeypatch.setattr(runner, "_sleep", lambda s: None)
    shots = []
    monkeypatch.setattr(runner, "_snapshot_failure", lambda i, s, r: shots.append(i))
    assert runner._exec_index(0) is True
    assert shots == []


# ----------------------------------------------------------------------
# 跳转：主循环不再按步骤类型判断（否则新加的 branch 跳不动）
# ----------------------------------------------------------------------
class _FakeGrabber:
    def grab(self, bbox=None):
        return np.zeros((8, 8, 3), dtype=np.uint8)

    def close(self):
        pass


def test_run_follows_branch_goto(monkeypatch):
    steps = [
        {"id": 1, "type": "branch", "cases": []},
        {"id": 2, "type": "wait", "ms": 1},
        {"id": 3, "type": "wait", "ms": 1},
    ]
    runner = make_runner(steps)
    monkeypatch.setattr(script_module.vision, "ScreenGrabber", lambda: _FakeGrabber())
    monkeypatch.setattr(script_module.inputs, "release_all", lambda: None)

    seen = []

    def fake_exec(index):
        seen.append(index)
        if index == 0:
            runner._last_goto_used = True      # branch 命中后就是这样表达的
            runner._goto_index = 2
        elif index == 2:
            runner.stop_event.set()            # 到了目标步骤就收工，别一直转
        return True

    monkeypatch.setattr(runner, "_exec_index", fake_exec)
    runner.run()
    assert seen == [0, 2]        # 跳过第 2 步（index 1），直接到第 3 步
