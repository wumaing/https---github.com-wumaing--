# -*- coding: utf-8 -*-
"""
键鼠宏：录制 + 回放 + 存取。

录制用 Windows 低级钩子（WH_KEYBOARD_LL / WH_MOUSE_LL），这是唯一能同时拿到
"扫描码 + 精确时间戳 + 鼠标绝对位置"的方式；钩子必须跑在有消息循环的线程里，
所以 Recorder 自己就是一个线程，stop() 通过 PostThreadMessage(WM_QUIT) 让它退出。

坐标系：一律存"目标窗口客户区相对坐标"，同时记录录制时的客户区尺寸。
回放时按当前客户区尺寸等比缩放 —— 换分辨率、窗口挪位置，宏还能用。
（这是它比"存屏幕绝对坐标"强的唯一理由，也是唯一要守住的约定。）

回放时的鼠标动作走 inputs.move_and_down / click_atomic：
移动和按下必须同批提交，否则全屏游戏会在中间把光标抢走，点偏几百像素。
"""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from ctypes import wintypes

from modules import config as cfg_module
from modules import inputs, jsonio, window

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
WM_RBUTTONDOWN, WM_RBUTTONUP = 0x0204, 0x0205
WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0207, 0x0208
WM_MOUSEWHEEL = 0x020A
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
LLKHF_EXTENDED = 0x01


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD)
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
user32.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

# 录制时要忽略的控制热键（这些是操作本程序的，录进去就死循环了）
DEFAULT_IGNORE_VKS = {0x78, 0x7A, 0x7B, 0x7C, 0x70}   # F9 F10 F11 F12 F1

KEY_NAMES = {
    0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x10: "shift", 0x11: "ctrl", 0x12: "alt",
    0x13: "pause", 0x14: "capslock", 0x1B: "esc", 0x20: "space", 0x21: "pageup", 0x22: "pagedown",
    0x23: "end", 0x24: "home", 0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down",
    0x2D: "insert", 0x2E: "delete", 0x5B: "win", 0xBA: ";", 0xBB: "=", 0xBC: ",",
    0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}
for _c in range(ord("A"), ord("Z") + 1):
    KEY_NAMES[_c] = chr(_c).lower()
for _d in range(ord("0"), ord("9") + 1):
    KEY_NAMES[_d] = chr(_d)
for _i in range(1, 13):
    KEY_NAMES[0x6F + _i] = f"f{_i}"


def key_name(vk: int, scan: int) -> str:
    return KEY_NAMES.get(vk) or f"vk{vk:02x}"


# ---------------------------------------------------------------------------
# 录制
# ---------------------------------------------------------------------------
class Recorder(threading.Thread):
    """低级钩子录制。stop() 之后把 events 交给调用方保存。"""

    def __init__(self, hwnd: int | None = None, flags: dict | None = None,
                 max_steps: int = 5000, log=None, ignore_injected: bool = True):
        super().__init__(daemon=True, name="MacroRecorder")
        self.hwnd = hwnd
        self.flags = flags or {}
        self.max_steps = max_steps
        self.log = log
        self.ignore_injected = ignore_injected   # 测试时可关掉，正常必须为 True
        self.events: list[dict] = []
        self.started_at = 0.0
        self.client_size = (0, 0)
        self.window_title = ""
        self._thread_id = 0
        self._ready = threading.Event()
        self._truncated = False
        self._kb_hook = None
        self._ms_hook = None
        self._last_move = (0.0, 0, 0)
        self._kb_proc = HOOKPROC(self._on_keyboard)
        self._ms_proc = HOOKPROC(self._on_mouse)

    # ------------------------------------------------------------------
    def run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        try:
            self._kb_hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, None, 0)
            self._ms_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_proc, None, 0)
            if not self._kb_hook or not self._ms_hook:
                code = ctypes.get_last_error()
                raise OSError(f"安装键盘/鼠标钩子失败（err={code}）")

            if self.hwnd and window.is_alive(self.hwnd):
                self.client_size = window.get_client_size(self.hwnd)
                self.window_title = window.win32gui.GetWindowText(self.hwnd)
            self.started_at = time.perf_counter()
            self._ready.set()
            if self.log:
                self.log.info("开始录制（F10 停止）—— 现在操作会被记录")

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:                                   # pragma: no cover
            self._ready.set()
            if self.log:
                self.log.error("录制失败：%s", exc)
        finally:
            try:
                if self._kb_hook:
                    user32.UnhookWindowsHookEx(self._kb_hook)
                if self._ms_hook:
                    user32.UnhookWindowsHookEx(self._ms_hook)
            except Exception:
                pass
            if self.log:
                self.log.info("录制结束，共 %d 步", len(self.events))

    # ------------------------------------------------------------------
    def stop(self, timeout: float = 2.0) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self.join(timeout=timeout)

    # ------------------------------------------------------------------
    def _record(self, event: dict) -> None:
        if len(self.events) >= self.max_steps:
            if not self._truncated:
                self._truncated = True
                if self.log:
                    self.log.warning("已达到 %d 步上限，后续操作不再记录", self.max_steps)
            return
        event["t"] = int((time.perf_counter() - self.started_at) * 1000)
        self.events.append(event)

    def _to_client(self, x: int, y: int) -> tuple[int, int]:
        if self.hwnd and window.is_alive(self.hwnd):
            try:
                return window.win32gui.ScreenToClient(self.hwnd, (x, y))
            except Exception:
                return x, y
        return x, y

    # ------------------------------------------------------------------
    def _on_keyboard(self, n_code, w_param, l_param):
        try:
            if n_code >= 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
                data = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if not (self.ignore_injected and (data.flags & LLKHF_INJECTED)):
                    vk, scan = int(data.vkCode), int(data.scanCode)
                    if vk not in DEFAULT_IGNORE_VKS and self.flags.get("keyboard", True):
                        self._record({
                            "type": "key_down" if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN) else "key_up",
                            "key": key_name(vk, scan),
                            "scan": scan,
                            "vk": vk,
                            "extended": bool(data.flags & LLKHF_EXTENDED),
                        })
        except Exception:
            pass
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _on_mouse(self, n_code, w_param, l_param):
        try:
            if n_code >= 0:
                data = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if not (self.ignore_injected and (data.flags & LLMHF_INJECTED)):
                    x, y = self._to_client(data.pt.x, data.pt.y)

                    if w_param == WM_MOUSEMOVE and self.flags.get("mouse_move", False):
                        now = time.perf_counter()
                        last_t, last_x, last_y = self._last_move
                        # 降采样：位移够大或时间够久才记一条，否则一秒几千条
                        if (now - last_t) >= 0.016 or abs(x - last_x) >= 8 or abs(y - last_y) >= 8:
                            self._last_move = (now, x, y)
                            self._record({"type": "mouse_move", "x": x, "y": y})

                    elif w_param in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN) \
                            and self.flags.get("mouse_click", True):
                        self._record({"type": "mouse_down", "x": x, "y": y,
                                      "button": {WM_LBUTTONDOWN: "left", WM_RBUTTONDOWN: "right",
                                                 WM_MBUTTONDOWN: "middle"}[w_param]})
                    elif w_param in (WM_LBUTTONUP, WM_RBUTTONUP, WM_MBUTTONUP) \
                            and self.flags.get("mouse_click", True):
                        self._record({"type": "mouse_up", "x": x, "y": y,
                                      "button": {WM_LBUTTONUP: "left", WM_RBUTTONUP: "right",
                                                 WM_MBUTTONUP: "middle"}[w_param]})
                    elif w_param == WM_MOUSEWHEEL and self.flags.get("wheel", True):
                        delta = ctypes.c_short((data.mouseData >> 16) & 0xFFFF).value
                        self._record({"type": "wheel", "delta": int(delta)})
        except Exception:
            pass
        return user32.CallNextHookEx(None, n_code, w_param, l_param)


# ---------------------------------------------------------------------------
# 回放
# ---------------------------------------------------------------------------
class Player(threading.Thread):
    def __init__(self, macro: dict, speed: float = 1.0, repeat: int = 0,
                 round_wait_ms: int = 0, log=None, on_round=None,
                 on_window_lost: str = "pause"):
        super().__init__(daemon=True, name="MacroPlayer")
        self.macro = macro
        self.speed = max(0.06, min(15.0, float(speed or 1.0)))
        self.repeat = int(repeat or 0)
        self.round_wait = max(0, int(round_wait_ms or 0)) / 1000.0
        self.log = log
        self.on_round = on_round
        # 目标窗口跑到后台时：pause = 原地等，continue = 照打
        self.on_window_lost = "continue" if str(on_window_lost).lower() == "continue" else "pause"
        self._stop_evt = threading.Event()
        self._pause = threading.Event()
        self.rounds_done = 0
        self.events_done = 0

    # ------------------------------------------------------------------
    def stop(self) -> None:
        self._stop_evt.set()

    def toggle_pause(self) -> None:
        if self._pause.is_set():
            self._pause.clear()
        else:
            self._pause.set()

    @property
    def paused(self) -> bool:
        return self._pause.is_set()

    def _wait_until(self, deadline: float) -> bool:
        while True:
            if self._stop_evt.is_set():
                return False
            while self._pause.is_set():
                if self._stop_evt.is_set():
                    return False
                time.sleep(0.05)
            remain = deadline - time.perf_counter()
            if remain <= 0:
                return True
            time.sleep(min(0.01, remain))

    # ------------------------------------------------------------------
    def _setup_geometry(self):
        """算出"录制尺寸 → 当前尺寸"的等比缩放与居中偏移。

        为什么是等比而不是"宽缩宽、高缩高"：
            16:10（2560×1600）录的宏，到 16:9（1920×1080）上，宽缩放 0.75、
            高缩放 0.675，两个方向不一样，画面被压扁，点会越往右下偏得越多。
            等比缩放 + 居中留边（letterbox）才能保住相对位置。

        返回 (hwnd, scale, ox, oy)。
        """
        info = self.macro.get("window") or {}
        title = (info.get("title") or "").strip()
        hwnd = window.find_window(title) if title else None
        scale, ox, oy = 1.0, 0, 0

        if hwnd:
            cur_w, cur_h = window.get_client_size(hwnd)
            rec_w = int(info.get("client_w") or 0)
            rec_h = int(info.get("client_h") or 0)
            if rec_w > 0 and rec_h > 0 and (cur_w, cur_h) != (rec_w, rec_h):
                scale = min(cur_w / rec_w, cur_h / rec_h)
                ox = int(round((cur_w - rec_w * scale) / 2))
                oy = int(round((cur_h - rec_h * scale) / 2))
                if self.log:
                    self.log.warning(
                        "客户区 %d×%d → %d×%d，按等比 %.3f 缩放（留边 %d,%d）",
                        rec_w, rec_h, cur_w, cur_h, scale, ox, oy)
        elif title:
            if self.log:
                self.log.warning("没找到窗口「%s」", window.mask_title(title))

        return hwnd, scale, ox, oy

    def _point(self, event: dict, hwnd, scale: float, ox: int, oy: int):
        x = int(round(event.get("x", 0) * scale)) + ox
        y = int(round(event.get("y", 0) * scale)) + oy
        if not hwnd:
            # 无 hwnd 时裸返回客户区坐标 = 往任意前台窗口上点，直接报错退出
            raise RuntimeError("未绑定目标窗口，拒绝回放坐标")
        if window.is_alive(hwnd):
            return window.client_to_screen(hwnd, x, y)
        return x, y

    # ------------------------------------------------------------------
    def run(self) -> None:
        events = list(self.macro.get("events") or [])
        if not events:
            if self.log:
                self.log.error("这个宏是空的，没有可回放的动作")
            return

        hwnd, scale, ox, oy = self._setup_geometry()
        if not hwnd:
            # 宏没记窗口、或目标窗口当前找不到：坐标换算是瞎猜、前台守卫也没靶子，
            # 注入会落在任意前台窗口上 —— 拒绝回放并报错，绝不绕过守卫照打
            if self.log:
                self.log.error("未绑定目标窗口，拒绝回放（请先把游戏窗口开出来，"
                               "或重新对着目标窗口录制宏）")
            return
        name = self.macro.get("name", "未命名")
        total_s = (events[-1].get("t", 0) / 1000.0) / self.speed
        if self.log:
            self.log.info("开始回放「%s」：%d 步，约 %.1f 秒/轮，速度 %.2f×%s",
                          name, len(events), total_s, self.speed,
                          "" if self.repeat == 0 else f"，共 {self.repeat} 轮")

        try:
            while not self._stop_evt.is_set():
                base = time.perf_counter()
                for event in events:
                    if not self._wait_until(base + (event.get("t", 0) / 1000.0) / self.speed):
                        return
                    if not self._wait_foreground(hwnd):
                        return
                    self._dispatch(event, hwnd, scale, ox, oy)
                    self.events_done += 1

                self.rounds_done += 1
                if self.on_round:
                    try:
                        self.on_round(self.rounds_done)
                    except Exception:
                        pass
                if self.repeat and self.rounds_done >= self.repeat:
                    break
                if self.round_wait and not self._wait_until(time.perf_counter() + self.round_wait):
                    break
        finally:
            try:
                inputs.release_all()
            except Exception:
                pass
            if self.log:
                self.log.info("回放结束：「%s」完成 %d 轮、%d 个动作",
                              name, self.rounds_done, self.events_done)

    def _wait_foreground(self, hwnd) -> bool:
        """
        回放前的守卫：目标窗口不在前台时，一个键、一次点击都不注入。

        为什么必须有：宏回放是无差别注入（SendInput/PostMessage 打的是当前焦点），
        用户 alt+tab 去看攻略的瞬间，宏还在按 F 和左键，那些键就全落在别的窗口上
        —— 轻则乱输入，重则在浏览器/聊天框里点出操作。

        on_window_lost = pause（默认）：原地等，切回来自动继续。
        on_window_lost = continue：用户明确要求"就算切走也照打"，放行。

        返回 False 表示等待期间被叫停，调用方应直接收工。
        """
        if not hwnd:
            # 守卫没有靶子等于没有守卫：拒绝注入（正常流程在 run() 里已经拦过，这是兜底）
            if self.log:
                self.log.error("未绑定目标窗口，拒绝注入")
            return False
        if self.on_window_lost == "continue":
            return True
        if window.is_foreground(hwnd):
            return True
        if self.log:
            self.log.warning("目标窗口不在前台，回放已暂停（切回去会自动继续；急停键随时可用）")
        while not self._stop_evt.is_set():
            if window.is_foreground(hwnd):
                if self.log:
                    self.log.info("目标窗口回到前台，继续回放")
                return True
            time.sleep(0.1)
        return False

    def _dispatch(self, event: dict, hwnd, scale: float, ox: int, oy: int) -> None:
        kind = event.get("type")
        if kind == "mouse_move":
            x, y = self._point(event, hwnd, scale, ox, oy)
            inputs.move_to(x, y)
        elif kind == "mouse_down":
            x, y = self._point(event, hwnd, scale, ox, oy)
            inputs.move_and_down(x, y, event.get("button", "left"))
        elif kind == "mouse_up":
            inputs.mouse_up(event.get("button", "left"))
        elif kind == "wheel":
            inputs.wheel(int(event.get("delta", 120)))
        elif kind == "key_down":
            inputs.key_down_scan(int(event.get("scan", 0)), bool(event.get("extended")))
        elif kind == "key_up":
            inputs.key_up_scan(int(event.get("scan", 0)), bool(event.get("extended")))


# ---------------------------------------------------------------------------
# 存取
# ---------------------------------------------------------------------------
def macro_dir() -> str:
    """宏目录：优先用设置里的 settings.macro_dir，没配就用项目下的 macros/。"""
    try:
        custom = str(cfg_module.load().get("settings", {}).get("macro_dir") or "").strip()
    except Exception:
        custom = ""
    try:
        path = cfg_module.resolve_path(custom or "macros")
    except ValueError:
        # 相对路径越出项目根（如 ../x）：拒绝穿越，回退默认目录
        path = os.path.join(cfg_module.BASE_DIR, "macros")
    os.makedirs(path, exist_ok=True)
    return path


def list_macros() -> list[dict]:
    folder = macro_dir()
    items = []
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith(".json"):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                continue                # 顶层不是对象的 JSON 不是宏，跳过不崩
            events = data.get("events") or []
            last_t = events[-1].get("t", 0) if events else 0
            items.append({
                "path": path,
                "file": name,
                "name": data.get("name") or os.path.splitext(name)[0],
                "steps": len(events),
                "duration_ms": last_t,
                "created_at": data.get("created_at", ""),
                "data": data,
            })
        except Exception:
            continue
    items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return items


def save_macro(name: str, recorder: Recorder) -> str:
    safe = "".join(ch for ch in (name or "宏") if ch not in '\\/:*?"<>|').strip() or "宏"
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = os.path.join(macro_dir(), f"{stamp}_{safe}.json")
    data = {
        "schema": 2,                 # 2 = 客户区相对坐标 + 尺寸，回放按等比换算
        "version": 1,
        "name": name or "宏",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "coord_space": "client",     # 事件里的 x/y 是客户区坐标，不是屏幕坐标
        "window": {
            "title": recorder.window_title,
            "client_w": recorder.client_size[0],
            "client_h": recorder.client_size[1],
        },
        "events": recorder.events,
    }
    # 原子写：宏是用户的劳动成果，半截 JSON 等于白录
    jsonio.atomic_write_json(path, data, indent=1)
    return path


def delete_macro(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except Exception:
        return False
