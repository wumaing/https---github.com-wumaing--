# -*- coding: utf-8 -*-
"""
连点 / 连摁 / 长按 引擎（v1.4：只点，不移鼠标）。

核心变化（相对 v1.2）：
    1. 不再移动光标。永远点"系统当前光标所在位置"，鼠标由玩家自己控制，
       连点器只负责按下/松开，所以不会抢光标、不会瞬移、不会把人拽回去。
    2. 速度用"节拍"保证：以每次按下的时刻为基准排下一拍，
       100 次/秒不会被按压时长和线程调度越拖越慢。
    3. 高精度等待：timeBeginPeriod(1) + 最后 1ms 自旋，实测 100 次/秒 能跑到 90+。
    4. 按压时长独立可调（1~200ms）。太短（<2ms）有些游戏按帧采样会漏点。

三种模式：
    click       连点：按下 → 松开 → 等到下一拍
    hold_click  连摁：按下 → 按住 hold → 松开 → 等到下一拍
    press_hold  长按：按下后一直不松，直到手动停止

安全设计（这类工具最容易出的事故就是"左键卡住不松"）：
    1. 停止时必定走 release_all()；
    2. 任何异常都不会跳过释放（try/finally）；
    3. 线程是 daemon，但主程序退出前会显式 stop()；
    4. 目标窗口不在前台可配置为"暂停等待"，避免点在别的程序上。
"""
from __future__ import annotations

import ctypes
import threading
import time

from modules import inputs, window

try:
    _winmm = ctypes.WinDLL("winmm")
except Exception:                                                   # pragma: no cover
    _winmm = None


class Clicker:
    """把连点参数丢进来就能跑；stop() 一定释放按键。"""

    def __init__(self, log=None):
        self.log = log
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.stats = {"count": 0, "started_at": 0.0, "last_gap_ms": 0.0, "stop_reason": ""}
        self.params: dict = {}

    # ------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self, params: dict) -> None:
        if self.running:
            return
        self.params = dict(params)
        self._stop.clear()
        # stop_reason: manual 手动 / repeat 点满次数 / timeout 到时长 / emergency 急停
        self.stats = {"count": 0, "started_at": time.time(), "last_gap_ms": 0.0, "stop_reason": ""}
        self._thread = threading.Thread(target=self._run, daemon=True, name="Clicker")
        self._thread.start()

    def stop(self, wait: float = 1.2) -> None:
        if not self.stats.get("stop_reason"):
            self.stats["stop_reason"] = "manual"
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=wait)
        # 兜底：不管线程有没有正常退出，都把键抬起来
        try:
            inputs.release_all()
        except Exception:
            pass

    # ------------------------------------------------------------------
    def _wait(self, seconds: float) -> bool:
        """高精度可打断等待，返回 False 表示要退出。

        为什么不用 time.sleep(seconds)：
            Windows 默认定时器精度 ~15.6ms，100 次/秒（10ms 一拍）会被拖成 60 次/秒。
            这里先用 timeBeginPeriod(1) 把精度提到 1ms，最后 1ms 再自旋补齐。
        """
        if seconds <= 0:
            return not self._stop.is_set()
        end = time.perf_counter() + seconds
        while True:
            if self._stop.is_set():
                return False
            remain = end - time.perf_counter()
            if remain <= 0:
                return True
            if remain > 0.02:
                # 长等待必须切片，否则按住 5 秒时按停止要等 5 秒才响应
                time.sleep(min(0.02, remain - 0.001))
            elif remain > 0.0015:
                time.sleep(remain - 0.001)
            else:
                while time.perf_counter() < end:
                    if self._stop.is_set():
                        return False
        return True

    def _check_foreground(self) -> bool:
        """需要前台时校验；不在前台先尝试切回来，仍失败就跳过这一轮。"""
        hwnd = self.params.get("hwnd")
        if not self.params.get("require_foreground", True) or not hwnd:
            return True
        if window.is_foreground(hwnd):
            return True
        window.activate(hwnd)
        if window.is_foreground(hwnd):
            return True
        if self.log:
            self.log.warning("目标窗口不在前台，连点已跳过本轮（避免误点其它程序）")
        return False

    # ------------------------------------------------------------------
    def _run(self) -> None:
        p = self.params
        mode = p.get("mode", "click")
        button = p.get("button", "left")
        interval = max(0.005, float(p.get("interval_ms", 50)) / 1000.0)
        press = max(0.001, float(p.get("press_ms", 5)) / 1000.0)
        hold = max(0.0, float(p.get("hold_ms", 300)) / 1000.0)
        repeat = int(p.get("repeat", 0) or 0)          # 0 = 无限
        delay = max(0.0, float(p.get("start_delay_ms", 0)) / 1000.0)
        max_seconds = float(p.get("max_seconds", 0) or 0)

        # 按压必须小于间隔，否则物理上到不了目标速度
        if press >= interval:
            press = max(0.001, interval - 0.001)
        # 连摁的按住时长同理：超过间隔就会把速度拖慢，这里直接压到间隔内
        if mode == "hold_click" and hold >= interval:
            hold = max(0.001, interval - 0.001)

        if _winmm:
            try:
                _winmm.timeBeginPeriod(1)
            except Exception:
                pass

        if self.log:
            mode_text = {"click": "连点", "hold_click": "连摁", "press_hold": "长按"}.get(mode, mode)
            speed = 1.0 / interval if mode != "press_hold" else 0
            if mode == "press_hold":
                self.log.info("连点已启动：长按 %s（按住不放，按停止热键才松开）", button)
            else:
                self.log.info("连点已启动：%s %s %.0f 次/秒（间隔 %.0fms，按压 %.0fms）",
                              mode_text, button, speed, interval * 1000, press * 1000)
            if mode == "hold_click":
                self.log.info("连摁每次按住 %.0fms（间隔内自动压缩）", hold * 1000)

        try:
            if not self._wait(delay):
                return

            # 长按：按下一次，挂着等停止（v1.4.3：不再按 hold_ms 自动松手）
            if mode == "press_hold":
                self._run_press_hold(button, max_seconds)
                return

            index = 0
            next_at = time.perf_counter()
            while not self._stop.is_set():
                if repeat and index >= repeat:
                    self.stats["stop_reason"] = "repeat"
                    break
                if max_seconds > 0 and time.time() - self.stats["started_at"] >= max_seconds:
                    self.stats["stop_reason"] = "timeout"
                    break
                if not self._check_foreground():
                    if not self._wait(0.3):
                        break
                    next_at = time.perf_counter()
                    continue

                # 补节拍：上一拍慢了就把等待补回来，保证长期平均速度
                gap = next_at - time.perf_counter()
                if gap > 0 and not self._wait(gap):
                    break

                t0 = time.perf_counter()
                if mode == "hold_click":
                    inputs.mouse_down(button)
                    if not self._wait(hold):
                        break
                    inputs.mouse_up(button)
                else:
                    inputs.mouse_down(button)
                    if not self._wait(press):
                        break
                    inputs.mouse_up(button)
                    # 连点模式下如果中途被停止，_wait 返回 False 时还没松开，
                    # 下面的 finally 会兜底释放，不会卡键。

                index += 1
                self.stats["count"] = index
                self.stats["last_gap_ms"] = (time.perf_counter() - t0) * 1000

                next_at = t0 + interval
                if next_at < time.perf_counter():
                    # 已经落后（比如游戏卡了一帧），不要疯狂补点，从现在重新起拍
                    next_at = time.perf_counter()
        except Exception as exc:                                    # pragma: no cover
            if self.log:
                self.log.error("连点线程异常：%s", exc)
        finally:
            # 关键兜底：无论如何都要松开，绝不留"按住不放"
            try:
                inputs.mouse_up(button)
            except Exception:
                pass
            try:
                inputs.release_all()
            except Exception:
                pass
            if _winmm:
                try:
                    _winmm.timeEndPeriod(1)
                except Exception:
                    pass
            if self.log:
                elapsed = max(0.001, time.time() - self.stats["started_at"])
                rate = self.stats["count"] / elapsed
                self.log.info("连点已停止，共 %d 次（实际 %.0f 次/秒）", self.stats["count"], rate)

    # ------------------------------------------------------------------
    def _run_press_hold(self, button: str, max_seconds: float) -> None:
        """长按：按下就不松，直到手动停止 / 急停 / 到达最长运行时间（默认不限）。

        v1.4.3 改动：以前这里会读 hold_ms，按够 300ms 就自动松手，
        结果"长按"变成"按住 0.3 秒的点一下"。现在完全无视 hold_ms——
        长按就是一直摁着，松不松由用户说了算。
        """
        while not self._stop.is_set() and not self._check_foreground():
            if not self._wait(0.3):
                return
        if self._stop.is_set():
            return

        inputs.mouse_down(button)
        self.stats["count"] = 1
        if self.log:
            self.log.info("长按中：鼠标键已按下不放，再按一次热键（或 F12）才松开")

        end_at = time.time() + max_seconds if max_seconds > 0 else None

        while not self._stop.is_set():
            if end_at and time.time() >= end_at:
                self.stats["stop_reason"] = "timeout"
                break
            time.sleep(0.02)

        inputs.mouse_up(button)
        if self.log:
            self.log.info("长按结束，鼠标键已松开")
