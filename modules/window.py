# -*- coding: utf-8 -*-
"""
窗口模块：找窗口、激活窗口、客户区坐标换算、窗口模式识别。

为什么全程用"客户区坐标"而不是屏幕坐标：
游戏窗口被拖动、被 Alt+Tab 后位置会变，写死屏幕坐标就废了；
用客户区坐标（相对窗口左上角），窗口挪到哪都能算对。
"""
from __future__ import annotations

import ctypes
import hashlib
import time

import win32api
import win32con
import win32gui

user32 = ctypes.windll.user32


def mask_title(title: str, keep: int = 2) -> str:
    """窗口标题脱敏：只留前 keep 个字符 + 短哈希，用于写日志。

    窗口标题可能带用户名、文档名、聊天对象这类 PII，完整落盘到 logs/run.log
    等于把隐私写进文件；留个前缀 + 哈希既能区分"是不是同一个窗口"，又读不出原文。
    """
    text = str(title or "").strip()
    if not text:
        return ""
    digest = hashlib.sha1(text.encode("utf-8", "ignore"),
                          usedforsecurity=False).hexdigest()[:8]
    return f"{text[:keep]}…#{digest}"


def enable_dpi_awareness() -> None:
    """
    声明"DPI 感知"。

    高分辨率屏幕常有 125%/150% 缩放，未声明 DPI 感知的进程拿到的坐标是"逻辑坐标"，
    而截图工具拿到的是"物理像素"，两者差一个缩放比例，
    会导致"模板匹配到的位置"和"实际点击的位置"错位。开机就声明最省事。
    """
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)      # 每显示器 DPI 感知
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


enable_dpi_awareness()

# 这些是系统外壳窗口，枚举时必须过滤掉，否则列表里全是垃圾
_SHELL_CLASSES = {
    "Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "Windows.UI.Core.CoreWindow", "ApplicationFrameWindow_Shell",
}


def list_windows() -> list[dict]:
    """列出当前所有可见的顶层窗口，用于 --list-windows 和后续 UI 的下拉框。"""
    items: list[dict] = []

    def _callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        if win32gui.GetParent(hwnd) != 0:          # 只要顶层窗口
            return
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return
        try:
            if win32gui.GetClassName(hwnd) in _SHELL_CLASSES:
                return
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        except Exception:
            return
        width, height = right - left, bottom - top
        if width < 200 or height < 150:            # 过滤掉小工具条/悬浮窗
            return
        items.append({
            "hwnd": hwnd,
            "title": title,
            "rect": (left, top, right, bottom),
            "size": (width, height),
        })

    win32gui.EnumWindows(_callback, None)
    items.sort(key=lambda x: -(x["size"][0] * x["size"][1]))  # 大窗口排前面
    return items


def find_window(keyword: str) -> int | None:
    """按标题关键字查找窗口；完全相等优先，其次子串匹配（忽略大小写）。"""
    keyword = (keyword or "").strip()
    if not keyword:
        return None
    candidates = list_windows()
    for item in candidates:
        if item["title"] == keyword:
            return item["hwnd"]
    lowered = keyword.lower()
    for item in candidates:
        if lowered in item["title"].lower():
            return item["hwnd"]
    return None


def resolve_window(keyword: str) -> int | None:
    """
    解析目标窗口：
    1. 配置了关键字 -> 只按关键字找；找不到就返回 None，**绝不退化成前台窗口**
       （否则会对着浏览器、设置面板乱点，这是"判断错误"最常见的原因）；
    2. 没配关键字 -> 用当前前台窗口（适合"先切到游戏再启动"的用法）。
    """
    keyword = (keyword or "").strip()
    if keyword:
        return find_window(keyword)

    fg = win32gui.GetForegroundWindow()
    if fg and win32gui.IsWindowVisible(fg) and win32gui.GetWindowText(fg).strip():
        return fg
    return None


def is_alive(hwnd: int) -> bool:
    return bool(hwnd) and bool(win32gui.IsWindow(hwnd))


def is_minimized(hwnd: int) -> bool:
    return bool(win32gui.IsIconic(hwnd))


def is_foreground(hwnd: int) -> bool:
    return win32gui.GetForegroundWindow() == hwnd


def get_client_size(hwnd: int) -> tuple[int, int]:
    """客户区尺寸（不含标题栏和边框）。"""
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    return right - left, bottom - top


def client_bbox_screen(hwnd: int) -> tuple[int, int, int, int]:
    """客户区在屏幕上的矩形 (left, top, right, bottom)，用于截图。"""
    width, height = get_client_size(hwnd)
    left, top = win32gui.ClientToScreen(hwnd, (0, 0))
    return left, top, left + width, top + height


def client_to_screen(hwnd: int, x: int, y: int) -> tuple[int, int]:
    """客户区坐标 -> 屏幕绝对坐标（点击前必须转换）。"""
    return win32gui.ClientToScreen(hwnd, (int(x), int(y)))


def activate(hwnd: int, wait: float = 0.25) -> bool:
    """
    把窗口切到前台。

    Windows 有"前台锁"：非前台进程直接 SetForegroundWindow 会被系统忽略（返回成功但没反应），
    全屏游戏尤其容易被挡。这里按成功率从高到低依次尝试，每一步都轮询确认真的切过去了：
      1) 先按一下 ALT 解除锁定 -> SetForegroundWindow（实测在 Win10/11 上最有效）
      2) SwitchToThisWindow（系统内部 API，对游戏窗口也常有效）
      3) AttachThreadInput 把输入线程附加到前台窗口后再置前
    """
    if not is_alive(hwnd):
        return False
    if is_minimized(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.35)
    if is_foreground(hwnd):
        return True

    def wait_ok(timeout: float = 0.7) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if is_foreground(hwnd):
                return True
            time.sleep(0.05)
        return False

    # 1) ALT 解锁 + SetForegroundWindow
    try:
        user32.keybd_event(0x12, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(0x12, 0, 2, 0)
        time.sleep(0.03)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    if wait_ok(0.6):
        return True

    # 2) SwitchToThisWindow
    try:
        user32.SwitchToThisWindow(hwnd, True)
    except Exception:
        pass
    if wait_ok(0.6):
        return True

    # 3) 附加输入线程
    cur_tid = win32api.GetCurrentThreadId()
    fg_hwnd = win32gui.GetForegroundWindow()
    attached: list[int] = []
    try:
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        target_tid = user32.GetWindowThreadProcessId(hwnd, None)
        if fg_tid and fg_tid != cur_tid:
            user32.AttachThreadInput(cur_tid, fg_tid, True)
            attached.append(fg_tid)
        if target_tid and target_tid != cur_tid:
            user32.AttachThreadInput(cur_tid, target_tid, True)
            attached.append(target_tid)
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    finally:
        for tid in attached:
            try:
                user32.AttachThreadInput(cur_tid, tid, False)
            except Exception:
                pass

    return wait_ok(wait + 0.4)


def detect_mode(hwnd: int) -> str:
    """
    自动识别窗口模式，返回 'windowed' / 'borderless' / 'fullscreen'。

    判断依据：
    - 有没有标题栏（WS_CAPTION）；
    - 客户区尺寸是否等于屏幕尺寸。
    注：独占全屏和无边框全屏在窗口样式上几乎一样，只能靠"是否等于屏幕尺寸"归为 fullscreen。
    """
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
    has_caption = bool(style & win32con.WS_CAPTION)
    client_w, client_h = get_client_size(hwnd)
    screen_w = user32.GetSystemMetrics(0)
    screen_h = user32.GetSystemMetrics(1)
    is_full = client_w >= screen_w - 2 and client_h >= screen_h - 2

    if not has_caption and is_full:
        return "fullscreen"
    if not has_caption:
        return "borderless"
    return "windowed"


MODE_TEXT = {
    "windowed": "窗口化（有标题栏）",
    "borderless": "无边框窗口化",
    "fullscreen": "全屏（无边框全屏或独占全屏）",
}
