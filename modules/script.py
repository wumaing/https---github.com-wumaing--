# -*- coding: utf-8 -*-
"""
图色脚本：步骤式执行器（P1）

一个脚本就是一份 JSON：
    {
      "version": 1,
      "name": "再来一局循环",
      "window": "Marvel Rivals",
      "loop": {"mode": "infinite", "count": 1, "interval_ms": 3000},
      "steps": [ {...}, {...} ]
    }

第一版支持的步骤（和设计文档 4.3 对齐，`if` 简化成"条件跳转"）：

    find_pic    找图：模板（可多张）+ ROI + 阈值 + 超时，任一命中即可
    find_color  找色：颜色 + 容差 + 占比门槛，适合血条/读条
    click       点击：点上一步命中的中心点，或点固定坐标
    key         按键：复用扫描码发送，可设按住时长和次数
    wait        等待：死等 ms，或等"画面稳定"
    if          条件跳转：上一步命中/没命中时跳到第 N 步

设计原则：
    1. 所有坐标都是**客户区相对坐标**，换分辨率只要等比缩放；
    2. 每步都有耗时和命中分数，日志按固定格式输出，方便对着卡住的步骤调；
    3. 窗口不在前台时绝不做识别/点击（否则对着别的程序乱点）；
    4. 线程可被 stop() 打断，点击走 click_atomic（移动+按下同一次提交）。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field

from . import config as cfg_module
from . import inputs, jsonio, vision, window

logger = logging.getLogger(__name__)

STEP_TYPES = {
    "find_pic": "找图",
    "find_color": "找色",
    "click": "点击",
    "key": "按键",
    "burst": "持续按键",
    "wait": "等待",
    "if": "条件跳转",
    "goto": "无条件跳转",
}

FAIL_POLICIES = {"retry": "重试", "skip": "跳过", "pause": "暂停"}


def script_dir() -> str:
    """脚本目录：优先读 config 里的 settings.script_dir，默认 scripts/。"""
    cfg = cfg_module.load()
    name = str(cfg.get("settings", {}).get("script_dir") or "scripts")
    path = name if os.path.isabs(name) else os.path.join(cfg_module.BASE_DIR, name)
    os.makedirs(path, exist_ok=True)
    return path


def _new_id(steps: list[dict]) -> int:
    return max([int(s.get("id", 0)) for s in steps] + [0]) + 1


def default_step(kind: str, steps: list[dict] | None = None) -> dict:
    """给界面用的默认步骤模板。"""
    sid = _new_id(steps or [])
    base = {"id": sid, "type": kind, "on_fail": "skip", "retry": 2}
    if kind == "find_pic":
        base.update({"templates": [], "roi": None, "threshold": 0.88,
                     "scales": [0.95, 1.0, 1.05], "timeout_ms": 3000})
    elif kind == "find_color":
        base.update({"colors": [], "tolerance": 12, "mode": "ratio",
                     "min_ratio": 0.3, "roi": None, "timeout_ms": 0})
    elif kind == "click":
        base.update({"target": "last_match", "x": 0, "y": 0,
                     "button": "left", "hold_ms": 60})
    elif kind == "key":
        base.update({"key": "e", "hold_ms": 60, "repeat": 1, "interval_ms": 80})
    elif kind == "burst":
        base.update({"keys": ["right", "e"], "duration_ms": 35000,
                     "interval_ms": 1000, "hold_ms": 60})
    elif kind == "wait":
        base.update({"mode": "fixed", "ms": 1000, "stable_ms": 300,
                     "timeout_ms": 15000, "diff": 8})
    elif kind == "if":
        base.update({"cond": "found", "goto": sid + 1})
    elif kind == "goto":
        base.update({"target": sid + 1})
    return base


def step_summary(step: dict) -> str:
    """列表里显示的一行摘要。"""
    kind = step.get("type")
    if kind == "find_pic":
        names = [os.path.basename(t) for t in step.get("templates", [])]
        tpl = " / ".join(names) if names else "未选模板"
        roi = step.get("roi")
        roi_text = "ROI" if roi else "全屏"
        return f"{tpl}  阈值{float(step.get('threshold', 0.88)):.2f}  {roi_text}"
    if kind == "find_color":
        colors = "、".join(str(c) for c in step.get("colors", [])) or "未设颜色"
        if step.get("mode") == "ratio":
            return f"{colors}  占比≥{float(step.get('min_ratio', 0.3)) * 100:.0f}%"
        return f"{colors}  容差{int(step.get('tolerance', 12))}"
    if kind == "click":
        where = "上一步命中点" if step.get("target") == "last_match" else f"({step.get('x')}, {step.get('y')})"
        return f"{where}  {({'left': '左键', 'right': '右键', 'middle': '中键'}).get(step.get('button', 'left'), '左键')}  按住{int(step.get('hold_ms', 60))}ms"
    if kind == "key":
        return f"{str(step.get('key', '')).upper()}  按住{int(step.get('hold_ms', 60))}ms × {int(step.get('repeat', 1))}"
    if kind == "burst":
        names = "、".join(str(k).upper() for k in step.get("keys", [])) or "未设按键"
        return (f"{names}  每{int(step.get('interval_ms', 1000))}ms 一轮，"
                f"持续{int(step.get('duration_ms', 0)) / 1000:.1f}秒")
    if kind == "wait":
        if step.get("mode") == "stable":
            return f"等画面稳定 {int(step.get('stable_ms', 300))}ms（上限{int(step.get('timeout_ms', 15000))}ms）"
        return f"固定等待 {int(step.get('ms', 1000))}ms"
    if kind == "if":
        cond = "上次找图/找色命中" if step.get("cond") == "found" else "上次找图/找色没命中"
        return f"{cond} → 跳到第 {int(step.get('goto', 0))} 步"
    if kind == "goto":
        return f"直接跳到第 {int(step.get('target', 0))} 步"
    return kind or "未知"


@dataclass
class StepResult:
    ok: bool = False
    score: float = 0.0
    cx: int = 0
    cy: int = 0
    ms: float = 0.0
    message: str = ""
    extra: dict = field(default_factory=dict)


class ScriptRunner(threading.Thread):
    """把 steps 跑起来；单步调试用 single_index。"""

    def __init__(self, script: dict, hwnd: int | None, settings: dict | None = None,
                 log=None, on_step=None, on_result=None, on_done=None,
                 single_index: int | None = None):
        super().__init__(daemon=True, name="ScriptRunner")
        self.script = script or {}
        self.steps = list(self.script.get("steps", []))
        self.hwnd = hwnd
        self.settings = dict(settings or {})
        self.log = log or logging.getLogger("script")
        self.on_step = on_step
        self.on_result = on_result
        self.on_done = on_done
        self.single_index = single_index

        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.current = -1
        self.results: dict[int, StepResult] = {}
        self.last_match: dict | None = None
        self._last_ok = False
        self._last_detect_ok = False      # 只记录"上一次找图/找色"是否命中，供 if 步骤使用
        self._last_goto_used = False
        self._goto_index = -1
        self._grabber: vision.ScreenGrabber | None = None
        self._templates = vision.TemplateCache()

    # ------------------------------------------------------------------
    # 对外控制
    # ------------------------------------------------------------------
    def stop(self) -> None:
        self.stop_event.set()

    def pause(self) -> None:
        self.pause_event.set()

    def resume(self) -> None:
        self.pause_event.clear()

    @property
    def paused(self) -> bool:
        return self.pause_event.is_set()

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------
    def run(self) -> None:
        try:
            self._grabber = vision.ScreenGrabber()
        except Exception as exc:
            self.log.error("截图器初始化失败：%s", exc)
            self._done()
            return

        try:
            if self.single_index is not None:
                ok = self._exec_index(int(self.single_index))
                self.log.info("单步执行结束：%s", "成功" if ok else "失败")
                return

            loop = self.script.get("loop", {}) or {}
            infinite = str(loop.get("mode", "infinite")) != "count"
            total_rounds = max(1, int(loop.get("count", 1) or 1))
            interval = max(0.0, float(loop.get("interval_ms", 0) or 0)) / 1000.0

            round_index = 0
            while not self.stop_event.is_set():
                round_index += 1
                if not infinite and round_index > total_rounds:
                    break
                self.log.info("—— 第 %d 轮开始 ——", round_index)

                goto = None
                index = 0
                while index < len(self.steps):
                    if self.stop_event.is_set():
                        break
                    self._wait_while_paused()
                    if self.stop_event.is_set():
                        break
                    step = self.steps[index]
                    ok = self._exec_index(index)
                    if step.get("type") in ("if", "goto") and ok and self._last_goto_used:
                        target = self._goto_index
                        self._last_goto_used = False
                        if 0 <= target < len(self.steps):
                            index = target
                            continue
                    index += 1

                if interval and not self.stop_event.is_set():
                    self._sleep(interval)
        except Exception as exc:                       # pragma: no cover
            self.log.exception("脚本线程异常：%s", exc)
        finally:
            self._done()

    def _done(self):
        if self._grabber:
            self._grabber.close()
            self._grabber = None
        try:
            inputs.release_all()
        except Exception:
            pass
        if self.on_done:
            try:
                self.on_done()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 单步
    # ------------------------------------------------------------------
    def _exec_index(self, index: int) -> bool:
        if index < 0 or index >= len(self.steps):
            return False
        step = self.steps[index]
        self.current = index
        if self.on_step:
            try:
                self.on_step(index)
            except Exception:
                pass

        started = time.perf_counter()
        kind = step.get("type")
        try:
            if kind == "find_pic":
                result = self._do_find_pic(step)
            elif kind == "find_color":
                result = self._do_find_color(step)
            elif kind == "click":
                result = self._do_click(step)
            elif kind == "key":
                result = self._do_key(step)
            elif kind == "burst":
                result = self._do_burst(step)
            elif kind == "wait":
                result = self._do_wait(step)
            elif kind == "if":
                result = self._do_if(step)
            elif kind == "goto":
                result = self._do_goto(step)
            else:
                result = StepResult(ok=False, message=f"未知步骤类型 {kind}")
        except Exception as exc:
            result = StepResult(ok=False, message=f"异常：{exc}")

        result.ms = (time.perf_counter() - started) * 1000.0
        self._last_ok = bool(result.ok)
        self.results[index] = result
        self.log.info("[步骤%d] %s %s 用时%.0fms",
                      index + 1, kind, result.message, result.ms)
        if self.on_result:
            try:
                self.on_result(index, result)
            except Exception:
                pass

        if not result.ok and self.single_index is None:
            policy = str(step.get("on_fail", "skip"))
            if policy == "pause":
                self.log.warning("[步骤%d] 失败，按设置暂停。改好后继续即可", index + 1)
                self.pause_event.set()
                self._wait_while_paused()
            elif policy == "retry":
                times = max(1, int(step.get("retry", 2) or 1))
                for attempt in range(times):
                    if self.stop_event.is_set():
                        break
                    self._sleep(0.25)
                    if self._exec_once_more(step, index):
                        return True
        return bool(result.ok)

    def _exec_once_more(self, step, index) -> bool:
        """on_fail=retry 时再来一次（不再递归处理失败策略，避免死循环）。"""
        started = time.perf_counter()
        kind = step.get("type")
        if kind == "find_pic":
            result = self._do_find_pic(step)
        elif kind == "find_color":
            result = self._do_find_color(step)
        elif kind == "click":
            result = self._do_click(step)
        elif kind == "key":
            result = self._do_key(step)
        elif kind == "wait":
            result = self._do_wait(step)
        else:
            result = StepResult(ok=False, message="该步骤不支持重试")
        result.ms = (time.perf_counter() - started) * 1000.0
        self.results[index] = result
        self.log.info("[步骤%d] 重试 %s 用时%.0fms", index + 1, result.message, result.ms)
        if result.ok:
            self._last_ok = True
        return bool(result.ok)

    # ------------------------------------------------------------------
    # 各类步骤实现
    # ------------------------------------------------------------------
    def _do_find_pic(self, step: dict) -> StepResult:
        templates = [t for t in step.get("templates", []) if t]
        if not templates:
            return StepResult(ok=False, message="没选模板")
        threshold = float(step.get("threshold", 0.88))
        scales = tuple(float(s) for s in (step.get("scales") or [1.0]))
        timeout = max(0, int(step.get("timeout_ms", 3000)))
        deadline = time.perf_counter() + timeout / 1000.0
        best_result = StepResult(ok=False, message="未命中")
        self._last_detect_ok = False

        while True:
            if self.stop_event.is_set():
                return StepResult(ok=False, message="已停止")
            self._wait_while_paused()
            if not self._ensure_window():
                return StepResult(ok=False, message="窗口不在前台")

            shot, offset_x, offset_y, roi = self._grab_client(step.get("roi"))
            if shot is None:
                return StepResult(ok=False, message="截图失败")

            best = None
            cur_w = self._client_width()
            for path in templates:
                tpl = self._templates.get(path)
                if tpl is None:
                    continue
                # 模板记过"录制时客户区宽"就按当前宽度自动缩放，否则用步骤里的档位
                tpl_scales = vision.auto_scales(path, cur_w, fallback=scales)
                found = vision.find_best(shot, tpl, threshold=threshold, scales=tpl_scales)
                if not found:
                    continue
                if best is None or found[4] > best[4]:
                    best = (found[0] + offset_x, found[1] + offset_y,
                            found[2], found[3], found[4], path)

            if best:
                cx, cy, w, h, score, path = best
                hit = score >= threshold
                message = (f"{os.path.basename(path)} 分数{score:.3f} "
                           f"{'命中' if hit else '未达阈值'}({cx},{cy})"
                           + (f" ROI{roi}" if roi else ""))
                if hit:
                    self.last_match = {"cx": cx, "cy": cy, "w": w, "h": h,
                                       "score": score, "template": path}
                    self._last_detect_ok = True
                    return StepResult(ok=True, score=score, cx=cx, cy=cy, message=message)
                self._last_detect_ok = False
                best_result = StepResult(ok=False, score=score, cx=cx, cy=cy, message=message)

            if time.perf_counter() >= deadline:
                return best_result
            self._sleep(0.12)

    def _do_find_color(self, step: dict) -> StepResult:
        colors = [c for c in step.get("colors", []) if str(c).strip()]
        if not colors:
            return StepResult(ok=False, message="没设颜色")
        if not self._ensure_window():
            return StepResult(ok=False, message="窗口不在前台")

        shot, offset_x, offset_y, roi = self._grab_client(step.get("roi"))
        if shot is None:
            return StepResult(ok=False, message="截图失败")

        found = vision.find_color(shot, colors,
                                  tolerance=int(step.get("tolerance", 12)),
                                  mode=str(step.get("mode", "ratio")),
                                  min_ratio=float(step.get("min_ratio", 0.3)))
        cx = found["cx"] + offset_x
        cy = found["cy"] + offset_y
        message = (f"{found.get('color')} 占比{found['ratio'] * 100:.1f}% "
                   f"像素{found['count']} ({cx},{cy})")
        if found["hit"]:
            self.last_match = {"cx": cx, "cy": cy, "w": found["width"],
                               "h": found["height"], "score": found["ratio"],
                               "template": "color"}
            self._last_detect_ok = True
            return StepResult(ok=True, score=found["ratio"], cx=cx, cy=cy, message=message)
        self._last_detect_ok = False
        return StepResult(ok=False, score=found["ratio"], cx=cx, cy=cy, message=message)

    def _do_click(self, step: dict) -> StepResult:
        if str(step.get("target", "last_match")) == "last_match":
            if not self.last_match:
                return StepResult(ok=False, message="上一步没有命中点")
            x, y = int(self.last_match["cx"]), int(self.last_match["cy"])
        else:
            x, y = int(step.get("x", 0)), int(step.get("y", 0))

        if not self._ensure_window():
            return StepResult(ok=False, message="窗口不在前台")

        jitter_x = int(self.settings.get("jitter_x", 0) or 0)
        jitter_y = int(self.settings.get("jitter_y", 0) or 0)
        if jitter_x or jitter_y:
            import random
            x += random.randint(-jitter_x, jitter_x)
            y += random.randint(-jitter_y, jitter_y)

        sx, sy = self._to_screen(x, y)
        hold = max(20, int(step.get("hold_ms", self.settings.get("press_ms", 60))))
        button = str(step.get("button", "left"))
        if bool(step.get("atomic", False)):
            # 一次性注入（移动+按下同一批）：全屏独占游戏用来防光标被拉回。
            # 但游戏 UI 需要一帧刷新 hover，太快反而点空，所以默认不用它。
            inputs.click_atomic(sx, sy, button=button, hold_ms=hold)
            return StepResult(ok=True, cx=x, cy=y,
                              message=f"点击客户区({x},{y}) → 屏幕({sx},{sy}) [一次注入]")
        # 默认：先把光标稳稳放到位，等界面刷新一帧，再原地按下去。
        settle = max(0, int(step.get("settle_ms", 120)))
        inputs.move_to(sx, sy)
        self._sleep(settle / 1000.0)
        inputs.mouse_press(button, hold_ms=hold)
        return StepResult(ok=True, cx=x, cy=y,
                          message=f"点击客户区({x},{y}) → 屏幕({sx},{sy}) [定位{settle}ms后按{button}]")

    def _do_key(self, step: dict) -> StepResult:
        key = str(step.get("key", "")).strip()
        if not key:
            return StepResult(ok=False, message="没设按键")
        if not self._ensure_window():
            return StepResult(ok=False, message="窗口不在前台")
        hold = max(10, int(step.get("hold_ms", self.settings.get("press_ms", 60))))
        repeat = max(1, int(step.get("repeat", 1)))
        gap = max(0, int(step.get("interval_ms", 80))) / 1000.0
        for index in range(repeat):
            if self.stop_event.is_set():
                break
            inputs.press(key, hold_ms=hold)
            if index < repeat - 1 and gap:
                self._sleep(gap)
        return StepResult(ok=True, message=f"按键 {key.upper()} × {repeat}")

    def _do_burst(self, step: dict) -> StepResult:
        """持续一段时间，每 interval_ms 把 keys 里的键轮流按一遍。

        给"技能持续 35 秒、期间一直输出"这种场景用；不能一次按住 35 秒，
        那样中间的右键/E 根本插不进去。
        """
        keys = [str(k).strip() for k in step.get("keys", []) if str(k).strip()]
        if not keys:
            return StepResult(ok=False, message="没设按键")
        duration = max(0, int(step.get("duration_ms", 5000)))
        interval = max(50, int(step.get("interval_ms", 1000)))
        hold = max(10, int(step.get("hold_ms", self.settings.get("press_ms", 60))))

        end = time.perf_counter() + duration / 1000.0
        rounds = 0
        taps = 0
        while time.perf_counter() < end:
            if self.stop_event.is_set():
                break
            self._wait_while_paused()
            if not self._ensure_window():
                return StepResult(ok=False, message="窗口不在前台，已中断")
            for key in keys:
                if self.stop_event.is_set():
                    break
                inputs.press(key, hold_ms=hold)
                taps += 1
            rounds += 1
            remain = end - time.perf_counter()
            if remain <= 0:
                break
            self._sleep(min(interval / 1000.0, remain))
        names = "/".join(k.upper() for k in keys)
        return StepResult(ok=True, message=f"{names} 持续{duration / 1000:.1f}秒，{rounds}轮共{taps}次")

    def _do_goto(self, step: dict) -> StepResult:
        self._last_goto_used = True
        self._goto_index = int(step.get("target", 0)) - 1
        return StepResult(ok=True, message=f"跳到第 {step.get('target')} 步")

    def _do_wait(self, step: dict) -> StepResult:
        if str(step.get("mode", "fixed")) == "stable":
            return self._wait_stable(step)
        ms = max(0, int(step.get("ms", 1000)))
        self._sleep(ms / 1000.0)
        return StepResult(ok=True, message=f"等待 {ms}ms")

    def _wait_stable(self, step: dict) -> StepResult:
        """连续两帧差异小于阈值，并且持续 stable_ms，才算画面稳定。"""
        stable_ms = max(50, int(step.get("stable_ms", 300)))
        timeout_ms = max(stable_ms, int(step.get("timeout_ms", 15000)))
        threshold = float(step.get("diff", 8))
        deadline = time.perf_counter() + timeout_ms / 1000.0
        prev = None
        stable_since = None
        last_diff = 255.0

        while time.perf_counter() < deadline:
            if self.stop_event.is_set():
                return StepResult(ok=False, message="已停止")
            self._wait_while_paused()
            if not self._ensure_window():
                return StepResult(ok=False, message="窗口不在前台")
            shot, _, _, _ = self._grab_client(None)
            if shot is None:
                return StepResult(ok=False, message="截图失败")
            if prev is not None:
                last_diff = vision.frame_diff(prev, shot)
                if last_diff <= threshold:
                    if stable_since is None:
                        stable_since = time.perf_counter()
                    elif (time.perf_counter() - stable_since) * 1000 >= stable_ms:
                        return StepResult(ok=True, score=last_diff,
                                          message=f"画面已稳定（帧差{last_diff:.1f}）")
                else:
                    stable_since = None
            prev = shot
            self._sleep(0.1)
        return StepResult(ok=False, score=last_diff,
                          message=f"等稳定超时（最后帧差{last_diff:.1f}）")

    def _do_if(self, step: dict) -> StepResult:
        cond = str(step.get("cond", "found"))
        # 这里判的是"上一次找图/找色"的结果，不是上一条命令；
        # 否则中间夹一个 wait，条件就永远成立了。
        ok = self._last_detect_ok if cond == "found" else (not self._last_detect_ok)
        if ok:
            self._last_goto_used = True
            self._goto_index = int(step.get("goto", 0)) - 1
            return StepResult(ok=True, message=f"条件成立 → 跳到第 {step.get('goto')} 步")
        return StepResult(ok=True, message="条件不成立，继续下一步")

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------
    def _ensure_window(self) -> bool:
        if not self.hwnd:
            return True
        if not window.is_alive(self.hwnd):
            self.log.error("目标窗口已关闭")
            self.stop_event.set()
            return False
        if window.is_foreground(self.hwnd):
            return True
        window.activate(self.hwnd)
        return window.is_foreground(self.hwnd)

    def _grab_client(self, roi):
        if self.hwnd:
            bbox = window.client_bbox_screen(self.hwnd)
        else:
            bbox = None
        screen = self._grabber.grab(bbox)
        if screen is None or screen.size == 0:
            return None, 0, 0, roi
        area, offset_x, offset_y = vision.crop_region(screen, roi)
        return area, offset_x, offset_y, roi

    def _to_screen(self, x: int, y: int) -> tuple[int, int]:
        if self.hwnd:
            return window.client_to_screen(self.hwnd, x, y)
        return int(x), int(y)

    def _client_width(self) -> int:
        """当前客户区宽度，用于模板自动缩放；拿不到返回 0（不缩放）。"""
        if not self.hwnd:
            return 0
        try:
            return int(window.get_client_size(self.hwnd)[0])
        except Exception:
            return 0

    def _sleep(self, seconds: float) -> None:
        """可被 stop 打断的 sleep。"""
        end = time.perf_counter() + max(0.0, seconds)
        while True:
            if self.stop_event.is_set():
                return
            remain = end - time.perf_counter()
            if remain <= 0:
                return
            time.sleep(min(0.02, remain))

    def _wait_while_paused(self) -> None:
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.05)


# ======================================================================
# 脚本文件读写
# ======================================================================
def list_scripts() -> list[dict]:
    """列出 scripts/*.json，按修改时间倒序。"""
    folder = script_dir()
    items = []
    for name in os.listdir(folder):
        if not name.lower().endswith(".json"):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            items.append({
                "name": data.get("name") or os.path.splitext(name)[0],
                "path": path,
                "steps": len(data.get("steps", [])),
                "mtime": os.path.getmtime(path),
            })
        except Exception:
            continue
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return items


def save_script(script: dict, path: str | None = None) -> str:
    """保存脚本，没给路径就按名字生成到 scripts/。"""
    folder = script_dir()
    if not path:
        safe = "".join(ch for ch in str(script.get("name") or "脚本")
                       if ch not in '\\/:*?"<>|').strip() or "脚本"
        path = os.path.join(folder, f"{safe}.json")
    # 原子写：写到一半被杀进程也不会留下半截 JSON（旧文件留一份 .bak）
    jsonio.atomic_write_json(path, script, indent=2)
    return path


def load_script(path: str) -> dict | None:
    data, error = jsonio.read_json(path)
    if error is not None:
        logger.warning("脚本读取失败（%s）：%s", path, error)
        return None
    return data


def delete_script(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except Exception:
        return False

