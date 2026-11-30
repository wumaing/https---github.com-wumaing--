# -*- coding: utf-8 -*-
"""
鼠标左键全局启停（可选功能）。

为什么单独做一个模块：
    键盘热键用 keyboard 库就够了，但"按一下鼠标左键开始/停止连点"必须监听鼠标；
    而连点器自己又会注入左键——不过滤就会自己触发自己，表现为疯狂开关。

三道过滤：
    1. LLMHF_INJECTED：忽略所有注入事件（SendInput 产生的点击都带这个标志），
       这样连点器自己点的每一下都不会反过来触发启停；
    2. 忽略点在自家窗口上的点击：否则你点界面上的"开始"按钮会再触发一次；
    3. 250ms 去抖：手抖、双击不会连发。

实现要点：
    低级鼠标钩子必须在"装了钩子的那个线程"里跑消息循环，
    所以这里是一个 Thread + GetMessageW 循环，stop() 用 PostThreadMessage(WM_QUIT) 退出。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

from modules import macro

user32 = macro.user32
kernel32 = macro.kernel32

GA_ROOT = 2
SWP_FLAGS_NONE = 0


class MouseHotkey(threading.Thread):
    """监听鼠标左键按下，触发一次 on_trigger()。"""

    def __init__(self, on_trigger, ignore_hwnd: int | None = None,
                 debounce_ms: int = 250, log=None):
        super().__init__(daemon=True, name="MouseHotkey")
        self.on_trigger = on_trigger
        self.ignore_hwnd = int(ignore_hwnd) if ignore_hwnd else None
        self.debounce = max(0.05, debounce_ms / 1000.0)
        self.log = log
        self._thread_id = 0
        self._hook = None
        self._proc = macro.HOOKPROC(self._on_mouse)
        self._ready = threading.Event()
        self._last_fire = 0.0

        # WindowFromPoint 需要按值传 POINT
        try:
            user32.WindowFromPoint.argtypes = (macro.POINT,)
            user32.WindowFromPoint.restype = wintypes.HWND
            user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
            user32.GetAncestor.restype = wintypes.HWND
        except Exception:
            pass

    # ------------------------------------------------------------------
    def run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        try:
            self._hook = user32.SetWindowsHookExW(macro.WH_MOUSE_LL, self._proc, None, 0)
            if not self._hook:
                raise OSError(f"安装鼠标钩子失败（err={ctypes.get_last_error()}）")
            self._ready.set()
            if self.log:
                self.log.info("鼠标左键启停已就绪（点在游戏里才生效，点本程序不算）")

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:                                    # pragma: no cover
            self._ready.set()
            if self.log:
                self.log.error("鼠标左键启停不可用：%s", exc)
        finally:
            try:
                if self._hook:
                    user32.UnhookWindowsHookEx(self._hook)
            except Exception:
                pass

    def stop(self, timeout: float = 1.5) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, macro.WM_QUIT, 0, 0)
        if self.is_alive():
            self.join(timeout=timeout)

    # ------------------------------------------------------------------
    def _is_own_window(self, pt) -> bool:
        if not self.ignore_hwnd:
            return False
        try:
            hwnd = user32.WindowFromPoint(pt)
            if not hwnd:
                return False
            root = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
            return int(root) == self.ignore_hwnd
        except Exception:
            return False

    def _on_mouse(self, n_code, w_param, l_param):
        try:
            if n_code >= 0 and w_param == macro.WM_LBUTTONDOWN:
                data = ctypes.cast(l_param, ctypes.POINTER(macro.MSLLHOOKSTRUCT)).contents
                injected = bool(data.flags & macro.LLMHF_INJECTED)
                if not injected:
                    now = time.perf_counter()
                    if now - self._last_fire >= self.debounce and not self._is_own_window(data.pt):
                        self._last_fire = now
                        try:
                            self.on_trigger()
                        except Exception:
                            pass
        except Exception:
            pass
        return user32.CallNextHookEx(None, n_code, w_param, l_param)
