# -*- coding: utf-8 -*-
"""
键鼠输入模块：全部基于 Win32 SendInput + 扫描码实现，不依赖第三方输入库。

为什么不用 pyautogui：
pyautogui 用 SetCursorPos + mouse_event，很多游戏（走 DirectInput）在后台或全屏时收不到；
SendInput 是把事件塞进系统输入队列的"正规通道"，配合扫描码（而不是虚拟键码）兼容性最好。

为什么鼠标走绝对坐标：
游戏里鼠标是"读位置"而不是"读增量"的，绝对坐标直接落到目标像素，不会因为加速度曲线跑偏。
"""
from __future__ import annotations

import ctypes
import math
import random
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

# 指针长度随系统位数变化，64 位下必须是 8 字节，否则结构体错位会导致 SendInput 失败
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


# ---------------------------------------------------------------------------
# SendInput 需要的三个结构体 + 联合体
# ---------------------------------------------------------------------------
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

# 屏幕指标：虚拟桌面（多显示器时覆盖全部）
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


# ---------------------------------------------------------------------------
# 键名 -> 虚拟键码（VK）。日常游戏用到的键基本都覆盖了
# ---------------------------------------------------------------------------
_VK_SPECIAL = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "numlock": 0x90, "scrolllock": 0x91, "printscreen": 0x2C,
    "num_enter": 0x0D, "numenter": 0x0D,
    "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
    ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0,
}
# 键名写成这些时按鼠标键处理：原地按下，不移动光标（游戏里"按右键"就是这种）
_MOUSE_BUTTON_ALIASES = {
    "mouse_left": "left", "lmb": "left",
    "mouse_right": "right", "rmb": "right",
    "mouse_middle": "middle", "mmb": "middle",
}
# 小键盘 0~9
for _i in range(10):
    _VK_SPECIAL[f"num{_i}"] = 0x60 + _i

# 脚本/宏里禁止注入的系统键：win+r 能开"运行"框、printscreen 能触发系统截图，
# 导入的第三方脚本一旦带这些键，就可能经系统 UI 执行任意命令（win→r→键入→enter）。
BLOCKED_SYSTEM_KEYS = {"win", "lwin", "rwin", "apps", "printscreen"}


def is_blocked_system_key(name: str) -> bool:
    """键名是否属于禁止注入的系统键（脚本 key/burst 步骤在发送前必须过滤）。"""
    return str(name or "").strip().lower() in BLOCKED_SYSTEM_KEYS

# 需要加"扩展键"标志的键，不加的话方向键、Home 之类会被识别成小键盘上的同号键
_EXTENDED_KEYS = {
    "insert", "delete", "del", "home", "end", "pageup", "pagedown",
    "left", "up", "right", "down", "rwin", "apps", "printscreen", "num_enter", "numenter",
}


def _resolve_key(name: str) -> tuple[int, bool]:
    """把键名解析成 (虚拟键码, 是否扩展键)。支持 '1'、'a'、'F1'、'ctrl'、'space' 等写法。"""
    raw = str(name).strip()
    key = raw.lower()
    if not key:
        raise ValueError("键位不能为空")

    # 单字母 / 单数字
    if len(key) == 1:
        if "a" <= key <= "z":
            return ord(key.upper()), False
        if "0" <= key <= "9":
            return ord(key), False

    # F1 ~ F12
    if key.startswith("f") and key[1:].isdigit():
        index = int(key[1:])
        if 1 <= index <= 24:
            return 0x70 + index - 1, False

    if key in _VK_SPECIAL:
        return _VK_SPECIAL[key], key in _EXTENDED_KEYS

    raise ValueError(f"无法识别的键位：{raw}")


def _send(inp: INPUT) -> None:
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


# ---------------------------------------------------------------------------
# 键盘
# ---------------------------------------------------------------------------
def key_down(name: str) -> None:
    vk, extended = _resolve_key(name)
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(0, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    _send(inp)


def key_up(name: str) -> None:
    vk, extended = _resolve_key(name)
    flags = KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(0, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    _send(inp)


def press(name: str, hold_ms: int = 60) -> None:
    """按一次键：按下 -> 保持 hold_ms 毫秒 -> 抬起。保持时长模拟真实手指，别设成 0。

    名字写成 mouse_right / rmb 之类时按鼠标键处理（原地按，不移动光标）。
    """
    alias = _MOUSE_BUTTON_ALIASES.get(str(name).strip().lower())
    if alias:
        mouse_press(alias, hold_ms)
        return
    key_down(name)
    if hold_ms > 0:
        time.sleep(hold_ms / 1000.0)
    key_up(name)


def combo(keys: list[str], hold_ms: int = 40) -> None:
    """组合键，例如 combo(['ctrl', 'c'])：按顺序按下，再逆序抬起。"""
    for key in keys:
        key_down(key)
        time.sleep(0.01)
    time.sleep(hold_ms / 1000.0)
    for key in reversed(keys):
        key_up(key)


# ---------------------------------------------------------------------------
# 鼠标
# ---------------------------------------------------------------------------
def get_cursor_pos() -> tuple[int, int]:
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def _mouse_flags(flags: int, dx: int = 0, dy: int = 0) -> None:
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(dx, dy, 0, flags, 0, 0)
    _send(inp)


def _abs_xy(x: int, y: int) -> tuple[int, int]:
    """屏幕坐标 -> SendInput 绝对坐标（0~65535 归一化）。"""
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN) or user32.GetSystemMetrics(0)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) or user32.GetSystemMetrics(1)
    nx = int(round((x - vx) * 65535 / max(vw - 1, 1)))
    ny = int(round((y - vy) * 65535 / max(vh - 1, 1)))
    return nx, ny


def click_atomic(x: int, y: int, button: str = "left", hold_ms: int = 45) -> None:
    """
    一步到位点击：移动 + 按下放在**同一次 SendInput** 里，抬起紧随其后。
    为什么必须这样：全屏游戏通常以原始输入方式接管鼠标，会不停用 SetCursorPos 把光标
    拉回自己的位置。如果先"慢慢移动"再点击，中间会被游戏改掉坐标，点击就落到别处
    （这正是"识别对了却点不到"的根因）。
    """
    nx, ny = _abs_xy(x, y)
    down, up = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]

    move_inp = INPUT(type=INPUT_MOUSE)
    move_inp.mi = MOUSEINPUT(nx, ny, 0,
                             MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, 0)
    down_inp = INPUT(type=INPUT_MOUSE)
    down_inp.mi = MOUSEINPUT(nx, ny, 0, down, 0, 0)

    # 两个事件一次性提交，中间没有时间窗让游戏改动光标
    arr = (INPUT * 2)(move_inp, down_inp)
    user32.SendInput(2, ctypes.cast(arr, ctypes.POINTER(INPUT)), ctypes.sizeof(INPUT))

    if hold_ms > 0:
        time.sleep(hold_ms / 1000.0)

    up_inp = INPUT(type=INPUT_MOUSE)
    up_inp.mi = MOUSEINPUT(nx, ny, 0, up, 0, 0)
    _send(up_inp)


def click_relative(dx: int, dy: int, button: str = "left", hold_ms: int = 45) -> None:
    """相对位移后再点击：raw input 游戏专用。

    这类游戏每帧会把系统光标拉回自己锁定的位置，所以绝对定位（click_atomic 里的
    MOUSEEVENTF_ABSOLUTE）经常"识别到了却点不动"。相对位移不会：游戏本身就是靠
    相对增量算自己的光标的，把同一个增量喂给它，它自己的光标就走到按钮上了。
    """
    down, up = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]
    if dx or dy:
        _mouse_flags(MOUSEEVENTF_MOVE, dx, dy)
        time.sleep(0.03)          # 留一帧给游戏应用位移、刷新 hover 状态
    _mouse_flags(down)
    if hold_ms > 0:
        time.sleep(hold_ms / 1000.0)
    _mouse_flags(up)


def mouse_press(button: str = "left", hold_ms: int = 45) -> None:
    """原地按一下鼠标键，**不移动光标**。

    游戏用 Raw Input 接管鼠标时，SendInput 的移动事件会被当成视角转动，
    所以"按右键瞄准/近战"只能走这条路径，不能借用 click_atomic。
    """
    down, up = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]
    _mouse_flags(down)
    if hold_ms > 0:
        time.sleep(hold_ms / 1000.0)
    _mouse_flags(up)


def move_to(x: int, y: int) -> None:
    """把鼠标瞬间移到屏幕坐标 (x, y)。"""
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN) or user32.GetSystemMetrics(0)
    vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) or user32.GetSystemMetrics(1)
    nx = int(round((x - vx) * 65535 / max(vw - 1, 1)))
    ny = int(round((y - vy) * 65535 / max(vh - 1, 1)))
    _mouse_flags(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def move_human(x: int, y: int, duration: float | None = None) -> None:
    """
    按人类习惯把鼠标挪到 (x, y)：
    - 二次贝塞尔曲线，路径带一点弧度（人手不会走直线）；
    - 速度用 ease-out 曲线，先快后慢，落点前减速；
    - 每步加亚像素抖动。
    """
    x0, y0 = get_cursor_pos()
    distance = math.hypot(x - x0, y - y0)
    if distance < 2:
        return
    if duration is None:
        duration = min(0.55, max(0.14, distance / 1800.0))
    steps = max(8, int(duration * 110))

    # 控制点：在两点连线中段向垂直方向随机偏移，形成自然弧线
    offset = random.uniform(-0.18, 0.18)
    mid_x = (x0 + x) / 2 - (y - y0) * offset
    mid_y = (y0 + y) / 2 + (x - x0) * offset

    for i in range(1, steps + 1):
        t = i / steps
        ease = 1 - (1 - t) ** 3               # 先快后慢
        px = (1 - ease) ** 2 * x0 + 2 * (1 - ease) * ease * mid_x + ease ** 2 * x
        py = (1 - ease) ** 2 * y0 + 2 * (1 - ease) * ease * mid_y + ease ** 2 * y
        px += random.uniform(-0.6, 0.6)
        py += random.uniform(-0.6, 0.6)
        move_to(int(px), int(py))
        time.sleep(duration / steps * random.uniform(0.7, 1.3))


def click(x: int | None = None, y: int | None = None, button: str = "left",
          hold_ms: int = 60, jitter_px: int = 0, human_move: bool = True) -> None:
    """
    点击鼠标。
    x/y 为 None 表示在当前位置点击；jitter_px 给坐标加随机偏移；human_move 走曲线轨迹。
    """
    if x is not None and y is not None:
        if jitter_px:
            x += random.randint(-jitter_px, jitter_px)
            y += random.randint(-jitter_px, jitter_px)
        if human_move:
            move_human(x, y)
        else:
            move_to(x, y)
            time.sleep(0.02)

    down, up = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }[button]

    _mouse_flags(down)
    time.sleep(hold_ms / 1000.0)
    _mouse_flags(up)


def release_all() -> None:
    """紧急停止时调用：把可能还按着的键和鼠标键都抬起来，避免"卡键"。"""
    for key in ("shift", "ctrl", "alt", "w", "a", "s", "d", "space"):
        try:
            key_up(key)
        except Exception:
            pass
    for up in (MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_MIDDLEUP):
        try:
            _mouse_flags(up)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 供"连点/连摁/长按"和"宏回放"使用的细粒度接口
# ---------------------------------------------------------------------------
_MOUSE_BUTTON_FLAGS = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}


def mouse_down(button: str = "left") -> None:
    _mouse_flags(_MOUSE_BUTTON_FLAGS[button][0])


def mouse_up(button: str = "left") -> None:
    _mouse_flags(_MOUSE_BUTTON_FLAGS[button][1])


def move_and_down(x: int, y: int, button: str = "left") -> None:
    """移动 + 按下，一次性提交（连摁/长按的开始动作，防游戏抢光标）。"""
    nx, ny = _abs_xy(x, y)
    down = _MOUSE_BUTTON_FLAGS[button][0]
    move_inp = INPUT(type=INPUT_MOUSE)
    move_inp.mi = MOUSEINPUT(nx, ny, 0,
                             MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, 0)
    down_inp = INPUT(type=INPUT_MOUSE)
    down_inp.mi = MOUSEINPUT(nx, ny, 0, down, 0, 0)
    arr = (INPUT * 2)(move_inp, down_inp)
    user32.SendInput(2, ctypes.cast(arr, ctypes.POINTER(INPUT)), ctypes.sizeof(INPUT))


def wheel(delta: int = 120) -> None:
    """滚轮：delta 正数向上，120 = 一格。"""
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(0, 0, delta & 0xFFFFFFFF, MOUSEEVENTF_WHEEL, 0, 0)
    _send(inp)


def key_down_scan(scan: int, extended: bool = False) -> None:
    """按扫描码按下（宏回放用，和录制到的数据一一对应）。"""
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(0, scan, flags, 0, 0)
    _send(inp)


def key_up_scan(scan: int, extended: bool = False) -> None:
    flags = KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(0, scan, flags, 0, 0)
    _send(inp)


MOUSEEVENTF_WHEEL = 0x0800

