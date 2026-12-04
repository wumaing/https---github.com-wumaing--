# -*- coding: utf-8 -*-
"""
游戏助手 · 图形界面（CustomTkinter）

页面结构（左侧导航）：
    智能挂机   原来的"自动开局 + 自动放技能"
    连点连摁   连点 / 连摁 / 长按，三种手感
    宏录制     键鼠录制 → 保存 → 回放（客户区相对坐标）
    设置       输入 / 录制 / 运行 / 快捷键
    图色脚本   列表式图色脚本：找图 / 找色 / 点击 / 按键 / 等待 / 条件跳转 / 无条件跳转 / 多分支

线程模型：
    引擎、连点、录制、回放全部跑在后台线程；
    界面只在主线程刷新，日志通过 logging Handler → queue → after() 轮询搬过来。
"""
from __future__ import annotations

import copy
import ctypes
import logging
import os
import queue
import sys
import threading
import time

# 按显示器真实 DPI 渲染：否则 150% 缩放下窗口会被系统整体拉伸，字会发虚。
# 必须在创建 Tk 根窗口之前调用。
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import customtkinter as ctk
from PIL import Image
from tkinter import Toplevel, filedialog

try:
    import keyboard          # 全局热键与热键录制都靠它
except Exception:
    keyboard = None

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_DIR)

from modules import config as cfg_module
from modules import inputs, macro as macro_module, mouse_hotkey, script as script_module, vision, window
from modules import ui_canvas
from modules.clicker import Clicker
from modules.engine import GameAutoEngine
from modules.ui_capture import capture_region, select_client_region
from modules.version import VERSION_TAG

# ---------------- 配色（沿用深色方案）----------------
BG = "#0d1117"
PANEL2 = "#1b2330"
CARD = "#141a24"
LINE = "#26303f"
TEXT = "#e6edf7"
MUTED = "#8a97ac"
DIM = "#5d6a7e"
ACCENT = "#2fd6b0"
ACCENT_HOVER = "#27bb99"
DANGER = "#c8435a"
DANGER_HOVER = "#b03a4e"
WARN = "#ffb020"

FONT = "Microsoft YaHei UI"
AUTO_WINDOW = "自动（当前前台窗口）"
TEMPLATE_LABELS = {"start_btn": "开始游戏", "replay_btn": "再来一次"}

PAGES = [
    ("clicker", "连点连按"),
    ("script", "图色脚本"),
    ("macro", "宏录制"),
    ("hang", "智能挂机"),
    ("settings", "设置"),
]


def f(size: int = 13, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT, size=size, weight=weight)


# ---------------- 缩略图（图片可视化共用） ----------------
# key 里带 mtime：重新采集覆盖同名模板后，缓存自动失效
_THUMB_CACHE: dict = {}
_THUMB_MAX = 80

# 读取结果的三态哨兵：让调用方能区分「没这图」和「图坏了」，各自给不同的占位提示
THUMB_OK = "ok"
THUMB_MISSING = "missing"
THUMB_CORRUPT = "corrupt"


def _thumb_status(path: str):
    """返回 (状态, 说明文字)。

    状态：THUMB_OK / THUMB_MISSING / THUMB_CORRUPT。区分三种情况的唯一目的
    是让界面给出更准的占位提示（「图片不存在」vs「图片损坏」），不报错中断。
    """
    if not path:
        return THUMB_MISSING, "图片不存在"
    if not os.path.exists(path):
        return THUMB_MISSING, "图片不存在"
    try:
        with Image.open(path) as im:
            im.load()
        return THUMB_OK, ""
    except Exception:
        return THUMB_CORRUPT, "图片损坏"


def _thumb_image(path: str, w: int, h: int):
    """把本地图片缩到 w×h 以内，返回 CTkImage；读不到返回 None。

    缓存同时负责“持有引用”：CTkImage 一旦被垃圾回收，界面上就会变空白，
    所以缩略图必须由模块级字典拴住。

    key 里带 mtime：同名模板被覆盖后 mtime 变化，缓存自动失效；损坏图也记一份
    负缓存（值 None 但 key 存在），避免每次界面刷新都重新解码同一张坏图。
    """
    try:
        if not path or not os.path.exists(path):
            return None
        mtime = os.stat(path).st_mtime_ns
        key = (os.path.abspath(path), mtime, w, h)
        if key in _THUMB_CACHE:
            return _THUMB_CACHE[key]
        try:
            image = Image.open(path).convert("RGBA")
        except Exception:
            _THUMB_CACHE[key] = None      # 坏图负缓存：下次直接返回 None，不再反复解码
            return None
        resample = getattr(Image, "Resampling", Image).LANCZOS
        image.thumbnail((w, h), resample)
        ctk_image = ctk.CTkImage(light_image=image, dark_image=image,
                                 size=(image.width, image.height))
        if len(_THUMB_CACHE) >= _THUMB_MAX:
            _THUMB_CACHE.clear()
        _THUMB_CACHE[key] = ctk_image
        return ctk_image
    except Exception:
        return None


def _abs_template(path: str) -> str:
    """脚本里存的是 templates/xxx.png 相对路径，转成绝对路径再读；越界路径返回空串。"""
    if not path:
        return ""
    try:
        return cfg_module.resolve_path(path)
    except ValueError:
        return ""


class ThumbOptionMenu(ctk.CTkButton):
    """带缩略图 + 悬停大图预览的下拉选择器。

    CTkOptionMenu 只能显示纯文字，塞不进缩略图，所以自建一个：
    一个按钮 + 点击弹 overrideredirect 的 Toplevel 下拉，选项左边带缩略图、
    悬停弹大图预览，点选项回调。`path=None` 的项是纯文字（如「未选模板」）。

    参数：
        items    list[dict]，每项 {"label", "path", "image"?}
        command  回调 fn(label, item)
        current  初始选中 label（None 用 placeholder）
    """

    _PREVIEW_W = 300
    _PREVIEW_H = 200
    _THUMB_W = 44
    _THUMB_H = 26

    def __init__(self, parent, items, command=None, width=180, height=28,
                 current=None, placeholder="未选模板", **kwargs):
        self._items = list(items or [])
        self._command = command
        self._current = current
        self._placeholder = placeholder
        self._menu = None
        self._preview = None
        self._preview_timer = None

        super().__init__(parent, text=self._current or placeholder, width=width,
                         height=height, corner_radius=6, font=f(11),
                         fg_color="#101720", hover_color="#182231", text_color=TEXT,
                         border_width=1, border_color=LINE, command=self._toggle, **kwargs)

    def get(self):
        return self._current

    def set(self, value):
        self._current = value
        self.configure(text=value or self._placeholder)

    def set_command(self, command):
        """设置选中回调。注意：本组件是 CTkButton，原生 command 已被 _toggle 占用，
        选中回调必须走这里，不能用 configure(command=...)。"""
        self._command = command

    # ---- 下拉开合 ----
    def _toggle(self):
        if self._menu is not None and self._menu.winfo_exists():
            self._close()
        else:
            self._open()

    def _open(self):
        if self._menu is not None and self._menu.winfo_exists():
            return
        menu = Toplevel(self)
        menu.overrideredirect(True)
        menu.attributes("-topmost", True)
        menu.configure(bg=PANEL2)

        self.update_idletasks()
        x = self.winfo_rootx()
        y = self.winfo_rooty() + self.winfo_height() + 2
        width = max(self.winfo_width(), 220)

        body = ctk.CTkFrame(menu, fg_color=PANEL2, corner_radius=8,
                            border_width=1, border_color=LINE)
        body.pack(fill="both", expand=True)

        rows = ctk.CTkScrollableFrame(body, fg_color="transparent")
        rows.pack(fill="both", expand=True, padx=4, pady=4)
        for item in self._items:
            self._build_item_row(rows, item)

        menu.update_idletasks()
        h = min(rows.winfo_reqheight() + 16, 320)
        menu.geometry(f"{width}x{h}+{x}+{y}")

        menu.bind("<Escape>", lambda _e: self._close())
        self._root = self.winfo_toplevel()
        self._menu = menu
        self._bind_id = None
        menu.focus_set()
        # 关键：延迟绑定全局点击。若此刻立刻 bind_all，打开本下拉的那一下
        # <Button-1> 会冒泡到这里被当成「点外部」，弹窗刚开就被关掉。
        self.after(50, self._bind_global_click)

    def _bind_global_click(self):
        if self._menu is not None and self._menu.winfo_exists():
            self._bind_id = self._root.bind_all("<Button-1>", self._on_global_click, add="+")

    def _build_item_row(self, parent, item):
        label = item.get("label", "")
        path = item.get("path")
        image = item.get("image")
        selected = (label == self._current)

        row = ctk.CTkFrame(parent, fg_color="#17352e" if selected else "transparent",
                           corner_radius=6)
        row.pack(fill="x", pady=1)

        if path is None:
            txt = ctk.CTkLabel(row, text=label, font=f(11),
                               text_color=TEXT if selected else MUTED, anchor="w")
            txt.pack(side="left", fill="x", expand=True, padx=10, pady=6)
            for w in (row, txt):
                w.bind("<Button-1>", lambda _e, it=item: self._pick(it))
            return

        if image is None:
            image = _thumb_image(path, self._THUMB_W, self._THUMB_H)
        if image is not None:
            pic = ctk.CTkLabel(row, text="", image=image, width=self._THUMB_W,
                               height=self._THUMB_H)
            pic.image = image
        else:
            pic = ctk.CTkLabel(row, text="缺", width=self._THUMB_W, height=self._THUMB_H,
                               font=f(9), text_color=DIM)
        pic.pack(side="left", padx=(8, 6), pady=4)

        txt = ctk.CTkLabel(row, text=label, font=f(11),
                           text_color=TEXT if selected else MUTED, anchor="w")
        txt.pack(side="left", fill="x", expand=True)

        for w in (row, pic, txt):
            w.bind("<Button-1>", lambda _e, it=item: self._pick(it))
            w.bind("<Enter>", lambda _e, p=path, it=item: self._schedule_preview(it, p))
            w.bind("<Leave>", lambda _e: self._cancel_preview())

    def _pick(self, item):
        self._current = item.get("label", "")
        self.configure(text=self._current or self._placeholder)
        self._close()
        if self._command:
            self._command(self._current, item)

    def _close(self):
        self._cancel_preview()
        if self._menu is not None and self._menu.winfo_exists():
            self._menu.destroy()
        self._menu = None
        # 精确解绑，别用 unbind_all 误伤其它组件/其它下拉的 bind_all
        bind_id = getattr(self, "_bind_id", None)
        if bind_id is not None:
            try:
                self._root.unbind("<Button-1>", bind_id)
            except Exception:
                pass
            self._bind_id = None

    def _on_global_click(self, event):
        if self._menu is not None and self._menu.winfo_exists():
            x, y = event.x_root, event.y_root
            if not self._point_in(x, y, self._menu):
                self._close()

    @staticmethod
    def _point_in(x, y, win):
        return (win.winfo_rootx() <= x <= win.winfo_rootx() + win.winfo_width()
                and win.winfo_rooty() <= y <= win.winfo_rooty() + win.winfo_height())

    # ---- 悬停大图预览 ----
    def _schedule_preview(self, item, path):
        if not path:
            return
        self._cancel_preview()
        self._preview_timer = self.after(250, lambda: self._show_preview(item, path))

    def _cancel_preview(self):
        if self._preview_timer is not None:
            try:
                self.after_cancel(self._preview_timer)
            except Exception:
                pass
            self._preview_timer = None
        if self._preview is not None and self._preview.winfo_exists():
            self._preview.destroy()
        self._preview = None

    def _show_preview(self, item, path):
        self._preview_timer = None
        status, hint = _thumb_status(path)
        image = _thumb_image(path, self._PREVIEW_W, self._PREVIEW_H) if status == THUMB_OK else None

        prev = Toplevel(self)
        prev.overrideredirect(True)
        prev.attributes("-topmost", True)
        box = ctk.CTkFrame(prev, fg_color="#0a0f16", corner_radius=8,
                           border_width=1, border_color=ACCENT)
        box.pack(fill="both", expand=True)

        if image is not None:
            pic = ctk.CTkLabel(box, text="", image=image)
            pic.image = image
            pic.pack(padx=6, pady=(6, 0))
        else:
            ctk.CTkLabel(box, text=hint or "图片不存在", font=f(11), text_color=DIM,
                         width=self._PREVIEW_W, height=self._PREVIEW_H).pack(padx=6, pady=(6, 0))

        meta = ""
        if status == THUMB_OK:
            try:
                with Image.open(path) as im:
                    meta = f"{im.width}×{im.height}px"
            except Exception:
                meta = ""
        ctk.CTkLabel(box, text=f"{item.get('label', '')}　{meta}".strip(),
                     font=f(9), text_color=MUTED, anchor="w").pack(fill="x", padx=8, pady=(2, 6))

        prev.update_idletasks()
        x = prev.winfo_pointerx() + 16
        y = prev.winfo_pointery() + 16
        sw, sh = prev.winfo_screenwidth(), prev.winfo_screenheight()
        rw, rh = prev.winfo_reqwidth(), prev.winfo_reqheight()
        if x + rw > sw:
            x = sw - rw - 8
        if y + rh > sh:
            y = sh - rh - 8
        prev.geometry(f"+{x}+{y}")
        self._preview = prev


# ---------------------------------------------------------------------------
# 热键录制：键名映射与展示格式
#   存储格式统一为 keyboard 库认识的 "ctrl+shift+z" 小写串；
#   展示格式为 "Ctrl + Shift + Z"，修饰键固定顺序 Ctrl、Alt、Shift、Win。
# ---------------------------------------------------------------------------
_HK_ORDER = ("ctrl", "alt", "shift", "win")
_HK_LABEL = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}
# 脚本里的「按键」支持鼠标键，录制条上也给三个鼠标按钮
_HK_MOUSE_LABEL = {"mouse_left": "鼠标左键", "mouse_right": "鼠标右键", "mouse_middle": "鼠标中键"}
_HK_MOUSE_ALIAS = {
    "lmb": "mouse_left", "left button": "mouse_left", "mouse left": "mouse_left",
    "rmb": "mouse_right", "right button": "mouse_right", "mouse right": "mouse_right",
    "mmb": "mouse_middle", "middle button": "mouse_middle", "mouse middle": "mouse_middle",
}


def _hk_key_text(key: str) -> str:
    """单个键的展示文字：字母数字大写，其余首字母大写（f9→F9，page up→Page Up）。"""
    low = str(key).lower()
    if low in _HK_MOUSE_LABEL:
        return _HK_MOUSE_LABEL[low]
    if len(key) == 1:
        return key.upper()
    return " ".join(word.capitalize() for word in key.split())


def _hk_format(mods, key: str = "") -> str:
    """拼展示串。mods 是集合，按固定顺序输出，主键在后。"""
    parts = [_HK_LABEL[m] for m in _HK_ORDER if m in mods]
    if key:
        parts.append(_hk_key_text(key))
    return " + ".join(parts)


def _hk_pretty(combo: str) -> str:
    """把存储串 ctrl+shift+z 转回展示串 Ctrl + Shift + Z。"""
    parts = [p for p in str(combo or "").lower().split("+") if p]
    if not parts:
        return "—"
    mods = {p for p in parts if p in _HK_ORDER}
    key = parts[-1] if parts[-1] not in _HK_ORDER else ""
    return _hk_format(mods, key) or "—"


def _hk_compact(combo: str) -> str:
    """紧凑展示串：Ctrl+Shift+Z。顶栏胶囊和设置页输入框用它，省地方。"""
    return _hk_pretty(combo).replace(" ", "")


def _hk_normalize(text: str) -> str:
    """把各种写法的热键（含手输）统一成 ctrl+shift+z 这种存储格式。"""
    alias = {"control": "ctrl", "ctl": "ctrl", "windows": "win", "cmd": "win", "super": "win"}
    raw = str(text or "").strip().lower().replace(" ", "")
    parts = [alias.get(p, p) for p in raw.split("+") if p]
    if not parts:
        return ""
    mods = [p for p in _HK_ORDER if p in parts]
    key = parts[-1] if parts[-1] not in _HK_ORDER else ""
    return "+".join(mods + ([key] if key else ""))


def _hk_from_display(text: str) -> str:
    """把界面上看到的展示串（含中文的「鼠标右键」）转回存储格式。

    存储格式是 inputs 模块认的那套：e / space / f9 / ctrl+shift+z / mouse_right。
    """
    raw = str(text or "").strip()
    if not raw or raw in ("未设置", "—"):
        return ""
    reverse = {v: k for k, v in _HK_MOUSE_LABEL.items()}
    parts = [reverse.get(p.strip(), p.strip()) for p in raw.replace("，", ",").split("+") if p.strip()]
    return "+".join(parts).lower().replace(" ", "")


_HK_PLAIN_SPECIAL = {
    "enter", "space", "tab", "backspace", "delete", "insert", "home", "end",
    "page up", "page down", "up", "down", "left", "right", "caps lock",
    "print screen", "pause", "esc",
}


def _hk_mod_name(name: str) -> str:
    """keyboard 给的键名归一：左右不分，control→ctrl，windows→win。"""
    low = str(name or "").strip().lower()
    for prefix in ("left ", "right "):
        if low.startswith(prefix):
            low = low[len(prefix):]
    return {"shift": "shift", "ctrl": "ctrl", "control": "ctrl",
            "alt": "alt", "windows": "win", "win": "win"}.get(low, low)


def _hk_check(name: str) -> str:
    """判断这个键能不能当热键主键；能就返回规范名，不能返回空串。"""
    low = str(name or "").strip().lower()
    if len(low) == 1 and low.isalnum():
        return low
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
        return low
    if low in _HK_PLAIN_SPECIAL:
        return low
    return ""


class QueueHandler(logging.Handler):
    """把日志塞进队列，由界面线程取出显示。"""

    def __init__(self, log_queue: queue.Queue):
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record):
        try:
            self.log_queue.put(self.format(record))
        except Exception:
            pass


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        self.title("游戏助手")
        self.geometry("1280x880")
        self.minsize(1180, 840)
        self.configure(fg_color=BG)

        self.config_path = cfg_module.DEFAULT_CONFIG_PATH
        self.cfg = cfg_module.load(self.config_path)

        self.engine: GameAutoEngine | None = None
        self.engine_thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()

        self.clicker = Clicker(log=logging.getLogger("clicker"))
        self.mouse_hotkey = None
        self._ck_combo = "f9"
        self._ck_guard_until = 0.0
        self.recorder: macro_module.Recorder | None = None
        self.player: macro_module.Player | None = None
        self.macro_rows: list[dict] = []
        self.selected_macro: dict | None = None

        # 图色脚本状态
        self.script = {"version": 1, "name": "新脚本", "window": "",
                       "loop": {"mode": "infinite", "count": 1, "interval_ms": 2000},
                       "steps": []}
        self.script_path: str | None = None
        self.script_paths: dict[str, str] = {}
        self.selected_step = -1
        self.step_rows: list[dict] = []
        # 步骤列表拖动排序（v1.6.5：按住 4px 即拖，只显示插入线，不再有跟随浮层）
        self._drag_src = -1
        self._drag_active = False
        self._press_pos = (0, 0)
        self._drop_index = 0
        self._drag_line = None         # 唯一的插入线（Toplevel，横跨列表，位于行间缝隙）
        self._auto_scroll_id = None    # 自动滚动的 after 句柄
        self._auto_scroll_dir = 0
        self.form_widgets: dict = {}
        self.form_spec: dict = {}
        self.form_maps: dict = {}
        self._form_roi = None
        self._form_templates: list[str] = []
        self.runner = None

        self.log_queue: queue.Queue = queue.Queue()
        self.ui_events: queue.Queue = queue.Queue()   # 后台线程 → 界面的安全通道

        # 轮询 UI 刷新的脏检查缓存：只有值真变了才 configure，避免每 150ms 无条件重绘导致卡顿
        self._ui_last: dict = {}
        self._poll_interval_ms = 200   # 运行时可被设置页覆盖
        self.skill_rows: list[dict] = []
        self.slider_widgets: dict[str, tuple[ctk.CTkSlider, ctk.CTkLabel]] = {}
        self.switch_widgets: dict[str, ctk.CTkSwitch] = {}
        self.template_labels: dict[str, dict] = {}
        self.window_titles: list[str] = []

        self.pages: dict[str, ctk.CTkFrame] = {}
        self.nav_buttons: dict[str, ctk.CTkButton] = {}
        self.set_entries: dict[str, ctk.CTkEntry] = {}
        self.set_switches: dict[str, ctk.CTkSwitch] = {}
        self.hotkey_entries: dict[str, ctk.CTkEntry] = {}
        self.top_chips: dict[str, tuple[ctk.CTkLabel, ctk.CTkLabel]] = {}

        self._build_top()
        self._build_log()       # 先占住底部，保证日志永远可见
        self._build_shell()     # 导航 + 页面容器
        self._build_page_hang()
        self._build_page_clicker()
        self._build_page_macro()
        self._build_page_script()
        self._build_page_settings()
        self._build_hotkey_overlay()    # 热键录制提示条，浮在所有内容之上
        self._show_page("clicker")

        # 启动页：游戏助手.exe --page=script 可以直接进某一页（给快捷方式 / 自检用）
        start_page = ""
        for arg in sys.argv[1:]:
            if arg.startswith("--page="):
                start_page = arg.split("=", 1)[1].strip()
        if start_page in self.pages:
            self.after(150, lambda: self._show_page(start_page))

        self._load_cfg_to_ui()
        self._setup_logging()
        self._register_hotkeys()
        self._refresh_macro_list()
        self._log("界面已就绪：左侧切换功能，F9 连点 / F10 录制 / F11 回放 / F12 急停")
        self.after(300, self._poll)

    # ==================================================================
    # 通用小部件
    # ==================================================================
    def _card(self, parent, width: int = 0) -> ctk.CTkFrame:
        frame = ctk.CTkFrame(parent, fg_color=PANEL2, corner_radius=12,
                             border_width=1, border_color=LINE)
        # 固定宽度的卡片必须在 pack 之前就把宽度定好，否则 Tk 会先按默认宽度分配，
        # 后面再 configure(width) 有时不会重新布局，窄窗口下会直接溢出到窗口外
        if width:
            frame.configure(width=width)
        return frame

    def _card_header(self, parent, title: str, subtitle: str = "") -> ctk.CTkFrame:
        header = ctk.CTkFrame(parent, fg_color="transparent", height=46)
        header.pack(fill="x", padx=14, pady=(6, 0))
        ctk.CTkLabel(header, text=title, font=f(14, "bold"), text_color=TEXT).pack(side="left")
        if subtitle:
            ctk.CTkLabel(header, text=subtitle, font=f(11), text_color=DIM).pack(side="left", padx=(8, 0))
        ctk.CTkFrame(parent, height=1, fg_color=LINE).pack(fill="x", padx=14, pady=(6, 0))
        return header

    def _entry(self, parent, value: str = "", width: int = 90) -> ctk.CTkEntry:
        entry = ctk.CTkEntry(parent, width=width, height=30, corner_radius=7, justify="center",
                             border_width=1, fg_color="#0f151d", border_color=LINE,
                             text_color=TEXT, font=f(12))
        entry.insert(0, str(value))
        return entry

    def _set_entry(self, entry, value):
        try:
            state = entry.cget("state")
        except Exception:
            state = "normal"
        if state in ("readonly", "disabled"):
            entry.configure(state="normal")
        entry.delete(0, "end")
        entry.insert(0, str(value))
        if getattr(entry, "_hk_readonly", False):
            entry.configure(state="readonly")
        elif state == "disabled":
            entry.configure(state="disabled")

    def _field_row(self, parent, label: str, hint: str = ""):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text=label, font=f(12), text_color="#c6d3e6", width=110,
                     anchor="w").pack(side="left")
        if hint:
            ctk.CTkLabel(row, text=hint, font=f(10), text_color=DIM, width=200,
                         anchor="w").pack(side="left", padx=(6, 0))
        return row

    # ==================================================================
    # 顶部
    # ==================================================================
    def _build_top(self):
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(12, 0))

        logo = ctk.CTkFrame(top, width=20, height=20, corner_radius=6, fg_color=ACCENT)
        logo.pack(side="left")
        logo.pack_propagate(False)

        ctk.CTkLabel(top, text="游戏助手", font=f(17, "bold"), text_color=TEXT).pack(side="left", padx=(8, 6))
        ctk.CTkLabel(top, text=VERSION_TAG, font=f(11), text_color=DIM, fg_color=PANEL2,
                     corner_radius=9, width=40, height=20).pack(side="left")

        # 右侧：热键胶囊（点一下就能改，改成录制式）
        for key in ("emergency_stop", "macro_play", "script_toggle", "macro_record", "clicker_toggle"):
            chip = ctk.CTkFrame(top, fg_color=PANEL2, corner_radius=9, border_width=1, border_color=LINE)
            chip.pack(side="right", padx=(8, 0))
            key_label = ctk.CTkLabel(chip, text="F9", font=f(9, "bold"), text_color=TEXT,
                                     fg_color="#0f151d", corner_radius=4, width=76, height=20)
            key_label.pack(side="left", padx=(6, 4), pady=6)
            text_label = ctk.CTkLabel(chip, text="", font=f(12), text_color=MUTED)
            text_label.pack(side="left", padx=(0, 8))
            self.top_chips[key] = (key_label, text_label)
            for widget in (chip, key_label, text_label):
                widget.bind("<Button-1>", lambda _e, k=key: self._start_hotkey_record(k))
                widget.bind("<Enter>", lambda _e, c=chip: c.configure(border_color=ACCENT))
                widget.bind("<Leave>", lambda _e, c=chip: c.configure(border_color=LINE))

        pill = ctk.CTkFrame(top, fg_color="#152b26", corner_radius=9, border_width=1, border_color="#2a5a4f")
        pill.pack(side="right", padx=(12, 0))
        self.status_dot = ctk.CTkLabel(pill, text="●", font=f(13), text_color="#8a97ac", width=14)
        self.status_dot.pack(side="left", padx=(8, 2), pady=6)
        self.status_label = ctk.CTkLabel(pill, text="待机中 · 已就绪", font=f(12, "bold"), text_color=MUTED)
        self.status_label.pack(side="left", padx=(0, 10))

        # 第二行：窗口选择
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(8, 0))

        ctk.CTkLabel(bar, text="窗口", font=f(12), text_color=DIM).pack(side="left")
        self.window_menu = ctk.CTkOptionMenu(
            bar, values=[AUTO_WINDOW], width=300, height=34, corner_radius=9,
            fg_color=PANEL2, button_color=PANEL2, button_hover_color="#222c3a",
            text_color=TEXT, font=f(13), dropdown_fg_color=PANEL2,
            dropdown_text_color=TEXT, dropdown_font=f(12),
            command=self._on_window_select,
        )
        self.window_menu.pack(side="left", padx=(8, 6))

        ctk.CTkButton(bar, text="⟳", width=36, height=34, corner_radius=9, font=f(14),
                      fg_color=PANEL2, hover_color="#222c3a", text_color=MUTED,
                      command=self._refresh_windows).pack(side="left")

        self.mode_label = ctk.CTkLabel(bar, text="模式：未检测", font=f(12), text_color=DIM)
        self.mode_label.pack(side="left", padx=14)

        self._refresh_windows(silent=True)

    # ==================================================================
    # 底部日志（全局常驻，切页不消失）
    # ==================================================================
    def _build_log(self):
        card = ctk.CTkFrame(self, fg_color=PANEL2, corner_radius=12,
                            border_width=1, border_color=LINE, height=116)
        card.pack(side="bottom", fill="x", padx=16, pady=(8, 10))
        card.pack_propagate(False)

        head = ctk.CTkFrame(card, fg_color="transparent", height=26)
        head.pack(fill="x", padx=14, pady=(4, 0))
        ctk.CTkLabel(head, text="运行日志", font=f(12, "bold"), text_color=TEXT).pack(side="left")
        ctk.CTkButton(head, text="清空", width=50, height=22, corner_radius=6, font=f(10),
                      fg_color="transparent", hover_color="#222c3a", text_color=DIM,
                      command=self._clear_log).pack(side="right")

        self.log_box = ctk.CTkTextbox(card, fg_color="#0a1017", corner_radius=8, height=72,
                                      font=ctk.CTkFont(family="Consolas", size=11),
                                      text_color="#b6c6da", border_width=1, border_color="#1f2836")
        self.log_box.pack(fill="both", expand=True, padx=12, pady=(2, 7))
        self.log_box.configure(state="disabled")

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _sync_chip_text(self):
        texts = {
            "clicker_toggle": "连点",
            "script_toggle": "脚本",
            "macro_record": "录制",
            "macro_play": "回放",
            "emergency_stop": "急停",
        }
        for key, (key_label, text_label) in self.top_chips.items():
            key_label.configure(text=_hk_compact(self.cfg.get("hotkeys", {}).get(key, "")))
            text_label.configure(text=texts.get(key, ""))
        if hasattr(self, "ck_shortcut_labels"):
            for key, label in self.ck_shortcut_labels.items():
                label.configure(text=_hk_compact(self.cfg.get("hotkeys", {}).get(key, "")))
        if hasattr(self, "script_hotkey_hint"):
            combo = _hk_compact(self.cfg.get("hotkeys", {}).get("script_toggle", ""))
            self.script_hotkey_hint.configure(
                text=(f"热键 {combo} 启停" if combo else "热键未设置"),
                text_color=(ACCENT if combo else DIM))

    # ==================================================================
    # 热键录制：点顶栏胶囊、设置页每行、连点页「录制新热键…」都走这里
    #   1) 进入录制态先摘掉所有全局热键，免得按 F9 直接把连点打开了
    #   2) 只按修饰键（Shift / Ctrl / Alt / Win）不完成绑定，显示 "Shift +"
    #   3) 只有「至少一个修饰键 + 一个主键」或「单独一个主键」才有效
    #   4) 主键松开即保存，Esc 取消
    # ==================================================================
    _HK_NAMES = {
        "clicker_toggle": "连点启停键",
        "script_toggle": "图色脚本启停键",
        "macro_record": "宏录制键",
        "macro_play": "宏回放键",
        "pause_resume": "挂机暂停 / 继续键",
        "emergency_stop": "一键急停键",
    }

    def _build_hotkey_overlay(self):
        """录制时浮在窗口下方的提示条。"""
        bar = ctk.CTkFrame(self, fg_color="#0f1620", corner_radius=14,
                           border_width=2, border_color=ACCENT)
        bar.grid_columnconfigure(0, weight=1, minsize=430)
        self.hk_title = ctk.CTkLabel(bar, text="", font=f(11), text_color=MUTED)
        self.hk_title.grid(row=0, column=0, pady=(14, 0))
        self.hk_value = ctk.CTkLabel(bar, text="等待按键…", font=f(24, "bold"), text_color=ACCENT)
        self.hk_value.grid(row=1, column=0, pady=(2, 0))
        self.hk_hint = ctk.CTkLabel(bar, text="", font=f(10), text_color=DIM)
        self.hk_hint.grid(row=2, column=0, pady=(2, 6))
        # 脚本里的「按键」可以填鼠标键，键盘钩子抓不到鼠标，就单给三个按钮
        self.hk_mouse_row = ctk.CTkFrame(bar, fg_color="transparent")
        self.hk_mouse_row.grid(row=3, column=0, pady=(0, 12))
        for text, name in (("鼠标左键", "mouse_left"), ("鼠标右键", "mouse_right"),
                           ("鼠标中键", "mouse_middle")):
            ctk.CTkButton(self.hk_mouse_row, text=text, width=84, height=26, corner_radius=7,
                          font=f(11), fg_color="#17222f", hover_color="#1e2c3d",
                          text_color="#6fa4ff", border_width=1, border_color="#2e4a6b",
                          command=lambda n=name: self._hk_pick_mouse(n)).pack(side="left", padx=4)
        self.hk_mouse_row.grid_remove()
        self.hk_overlay = bar
        self._hk_recording = None
        self._hk_mods = set()
        self._hk_pending = ""
        self._hk_poll_id = None
        self._hk_commit_id = None
        self._hk_hook = None
        self._hk_queue = queue.Queue()
        self._hk_callback = None

    def _start_hotkey_record(self, target: str, on_done=None, title: str = "",
                             current_text: str = "", allow_mouse: bool = False):
        """进入录制态：挂一个键盘钩子听真实按键，同时把全局热键摘掉。

        为什么不用 Tk 的 <KeyPress>：Windows 下单独按 Shift 根本不会派发
        KeyPress 事件，没法实现"单按 Shift 显示 Shift +"。钩子能拿到每一次
        按下/松开，包括修饰键、包括游戏窗口有焦点的时候。

        传 on_done 时录到的组合交给它（脚本步骤的按键就走这条路），
        不传就按老规矩写进配置的热键表。
        """
        if self._hk_recording:
            return
        if getattr(self, "recorder", None) is not None:
            self._log("正在录制宏，先停下录制再改热键")
            return
        if keyboard is None:
            self._log("没装 keyboard 库，热键录制用不了")
            return

        # 摘掉全局热键和鼠标钩子，免得按到 F9 直接把连点打开了
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        try:
            if self.mouse_hotkey:
                self.mouse_hotkey.stop()
                self.mouse_hotkey = None
        except Exception:
            pass

        self._hk_recording = target
        self._hk_mods = set()
        self._hk_pending = ""
        self._hk_poll_id = None
        self._hk_commit_id = None
        self._hk_callback = on_done
        self._hk_queue = queue.Queue()
        try:
            self._hk_hook = keyboard.hook(self._hk_on_global)
        except Exception as exc:
            self._hk_hook = None
            self._hk_recording = None
            self._hk_callback = None
            self._log(f"键盘钩子没挂上：{exc}")
            return

        current = current_text or (_hk_compact(self.cfg.get("hotkeys", {}).get(target, "")) or "未设置")
        self.hk_title.configure(text=f"录「{title or self._HK_NAMES.get(target, target)}」　现在是 {current}")
        self.hk_value.configure(text="等待按键…", text_color=ACCENT)
        self.hk_hint.configure(text="只按 Shift / Ctrl / Alt 不算数 · Esc 取消", text_color=DIM)
        if allow_mouse:
            self.hk_mouse_row.grid()
        else:
            self.hk_mouse_row.grid_remove()
        self.hk_overlay.place(relx=0.5, rely=0.82, anchor="s")
        self.hk_overlay.lift()
        self._hk_poll()

    def _hk_on_global(self, event):
        """钩子线程里只往队列塞，绝不碰界面控件。"""
        try:
            self._hk_queue.put((event.event_type, event.name))
        except Exception:
            pass

    def _hk_poll(self):
        """界面线程每 30ms 取一次录制队列。"""
        if not self._hk_recording:
            return
        try:
            while True:
                kind, name = self._hk_queue.get_nowait()
                if kind == "down":
                    self._hk_handle_down(name)
                else:
                    self._hk_handle_up(name)
                if not self._hk_recording:
                    return
        except queue.Empty:
            pass
        except Exception as exc:
            self._log(f"录制热键出错：{exc}")
        if self._hk_recording:
            self._hk_poll_id = self.after(30, self._hk_poll)

    def _hk_handle_down(self, raw: str):
        name = _hk_mod_name(raw)
        # 修饰键：只更新显示，不完成绑定
        if name in _HK_ORDER:
            self._hk_mods.add(name)
            head = _hk_format(self._hk_mods)
            self.hk_value.configure(text=f"{head} +", text_color=WARN)
            self.hk_hint.configure(text="接着按一个主键（字母 / 数字 / 功能键）", text_color=MUTED)
            return

        key = _hk_check(name)
        if not key:
            self.hk_hint.configure(text=f"这个键先不支持（{name}），换一个", text_color=DANGER)
            return
        if key == "esc":
            self._stop_hotkey_record(cancelled=True)
            return
        if key == self._hk_pending:
            return

        self._hk_pending = key
        self.hk_value.configure(text=_hk_format(self._hk_mods, key), text_color=ACCENT)
        self.hk_hint.configure(text="松开就保存 · Esc 取消", text_color=DIM)
        if self._hk_commit_id:
            try:
                self.after_cancel(self._hk_commit_id)
            except Exception:
                pass
        # 兜底：万一 up 事件丢了，260ms 后照样保存
        self._hk_commit_id = self.after(260, self._hk_commit)

    def _hk_handle_up(self, raw: str):
        name = _hk_mod_name(raw)
        if name in _HK_ORDER:
            if self._hk_pending:
                self._hk_commit()
                return
            self._hk_mods.discard(name)
            head = _hk_format(self._hk_mods)
            self.hk_value.configure(text=f"{head} +" if head else "等待按键…",
                                    text_color=WARN if head else ACCENT)
            return
        if self._hk_pending and _hk_check(name) == self._hk_pending:
            self._hk_commit()

    def _hk_commit(self):
        target, key = self._hk_recording, self._hk_pending
        if not target or not key:
            return
        mods = [m for m in _HK_ORDER if m in self._hk_mods]
        combo = "+".join(mods + [key])
        callback = self._hk_callback
        self._stop_hotkey_record(cancelled=False)
        if callback is not None:
            try:
                callback(combo)
            except Exception as exc:
                self._log(f"写回按键失败：{exc}")
            return
        self._apply_hotkey(target, combo)

    def _hk_pick_mouse(self, name: str):
        """录制条上的鼠标键按钮：键盘钩子抓不到鼠标，就手动选。"""
        if not self._hk_recording:
            return
        self._hk_mods = set()
        self._hk_pending = name
        self._hk_commit()

    def _stop_hotkey_record(self, cancelled: bool = False):
        for timer in (self._hk_poll_id, self._hk_commit_id):
            if timer:
                try:
                    self.after_cancel(timer)
                except Exception:
                    pass
        self._hk_poll_id = None
        self._hk_commit_id = None
        if self._hk_hook is not None and keyboard is not None:
            try:
                keyboard.unhook(self._hk_hook)      # 摘掉键盘钩子
            except Exception:
                pass
        self._hk_hook = None
        self._hk_recording = None
        self._hk_mods = set()
        self._hk_pending = ""
        self._hk_callback = None
        try:
            self.hk_mouse_row.grid_remove()
        except Exception:
            pass
        try:
            self.hk_overlay.place_forget()
        except Exception:
            pass
        self._register_hotkeys()      # 把刚才摘掉的全局热键装回去
        if cancelled:
            self._log("已取消热键录制")

    def _apply_hotkey(self, target: str, combo: str):
        combo = _hk_normalize(combo)
        if not combo:
            return
        self.cfg.setdefault("hotkeys", {})[target] = combo
        entry = self.hotkey_entries.get(target)
        if entry is not None:
            self._set_entry(entry, _hk_compact(combo))
        if target == "clicker_toggle":
            self._ck_combo = combo
            self._sync_ck_hotkey_widget()
            self._refresh_ck_banner()
        try:
            cfg_module.save(self.cfg, self.config_path)
        except Exception:
            pass
        self._register_hotkeys()
        self._sync_chip_text()
        self._log(f"{self._HK_NAMES.get(target, target)} 改为 {_hk_pretty(combo)}")

    # ==================================================================
    # 骨架：左侧导航 + 页面容器
    # ==================================================================
    def _build_shell(self):
        shell = ctk.CTkFrame(self, fg_color="transparent")
        shell.pack(fill="both", expand=True, padx=16, pady=(10, 0))

        nav = ctk.CTkFrame(shell, fg_color=PANEL2, corner_radius=12,
                           border_width=1, border_color=LINE, width=150)
        nav.pack(side="left", fill="y", padx=(0, 12))
        nav.pack_propagate(False)

        for index, (key, label) in enumerate(PAGES):
            button = ctk.CTkButton(
                nav, text=label, anchor="w",
                height=40, corner_radius=9, font=f(13),
                fg_color="transparent", hover_color="#222c3a",
                text_color=MUTED,
                command=lambda k=key: self._show_page(k),
            )
            button.pack(fill="x", padx=10, pady=(14 if index == 0 else 4, 0))
            self.nav_buttons[key] = button

        hint = ctk.CTkLabel(nav, text="F12 一键全停", font=f(10), text_color=DIM)
        hint.pack(side="bottom", pady=(0, 12))

        self.page_host = ctk.CTkFrame(shell, fg_color="transparent")
        self.page_host.pack(side="left", fill="both", expand=True)
        self.page_host.grid_rowconfigure(0, weight=1)
        self.page_host.grid_columnconfigure(0, weight=1)

        for key, _ in PAGES:
            page = ctk.CTkFrame(self.page_host, fg_color="transparent")
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = page

    def _show_page(self, key: str):
        self.pages[key].tkraise()
        for name, button in self.nav_buttons.items():
            active = name == key
            button.configure(fg_color=("#17352e" if active else "transparent"),
                             text_color=(ACCENT if active else MUTED))
        # v1.6：第一次进脚本页时自动抓一张画面，省得用户还要先点「刷新截图」
        if key == "script":
            canvas = getattr(self, "script_canvas", None)
            if canvas is not None and canvas.shot is None:
                canvas.after(150, lambda: canvas.refresh(quiet=True))

    # ==================================================================
    # 页面 1：智能挂机（原功能，逻辑未改）
    # ==================================================================
    def _build_page_hang(self):
        page = self.pages["hang"]
        self._build_footer(page)     # 先占底部
        self._build_body(page)       # 剩余给主体

    def _build_body(self, parent):
        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, pady=(10, 0))

        # ---------- 左：技能 ----------
        self.skill_card = self._card(body)
        self.skill_card.pack(side="left", fill="both", expand=True, padx=(0, 12))
        header = self._card_header(self.skill_card, "技能配置", "按冷却轮询，优先级数字越小越先按")
        ctk.CTkButton(header, text="＋ 新增", width=76, height=28, corner_radius=7, font=f(12),
                      fg_color="#17222f", hover_color="#1e2c3d", text_color="#6fa4ff",
                      border_width=1, border_color="#2e4a6b",
                      command=self._on_add_skill).pack(side="right")

        # 小工具条：全部启用 / 全部停用 / 计数
        toolbar = ctk.CTkFrame(self.skill_card, fg_color="transparent")
        toolbar.pack(fill="x", padx=14, pady=(6, 2))
        ctk.CTkLabel(toolbar, text="技能表", font=f(12, "bold"), text_color="#c6d3e6").pack(side="left")
        self.skill_count = ctk.CTkLabel(toolbar, text="0 条 · 启用 0 条", font=f(11), text_color=DIM)
        self.skill_count.pack(side="left", padx=(8, 0))
        for text, value in (("全部停用", False), ("全部启用", True)):
            ctk.CTkButton(toolbar, text=text, width=64, height=24, corner_radius=6, font=f(10),
                          fg_color="transparent", hover_color="#222c3a", text_color=DIM,
                          command=lambda v=value: self._set_all_skills(v)).pack(side="right", padx=(6, 0))

        # 表头：列宽和行内完全一致，避免"表头对不上"
        col_frame = ctk.CTkFrame(self.skill_card, fg_color="transparent")
        col_frame.pack(fill="x", padx=(12, 38), pady=(2, 0))
        self._config_columns(col_frame)
        for index, text in enumerate(("键位", "技能名", "冷却（秒）", "优先级", "长按（ms）", "启用", "")):
            ctk.CTkLabel(col_frame, text=text, font=f(10), text_color=DIM,
                         anchor="w" if index == 1 else "center").grid(
                row=0, column=index, padx=(4, 4), sticky="ew")

        self.skill_list = ctk.CTkScrollableFrame(self.skill_card, fg_color="transparent", height=150)
        self.skill_list.pack(fill="both", expand=True, padx=12, pady=(2, 0))

        hint = ctk.CTkFrame(self.skill_card, fg_color="transparent")
        hint.pack(fill="x", padx=14)
        ctk.CTkLabel(hint, text="提示：只配战斗技能，不要把移动键（WASD）加进来；冷却按游戏内实际 CD 填",
                     font=f(11), text_color=DIM).pack(side="left", pady=(2, 4))

        stats = ctk.CTkFrame(self.skill_card, fg_color="transparent")
        stats.pack(fill="x", padx=12, pady=(2, 14))
        self.stat_values = {}
        for key, (caption, init) in {
            "runtime": ("本次运行时长", "0分00秒"),
            "rounds": ("已完成对局", "0局"),
            "presses": ("技能触发次数", "0次"),
        }.items():
            tile = ctk.CTkFrame(stats, fg_color=CARD, corner_radius=9, border_width=1, border_color="#1f2836")
            tile.pack(side="left", fill="x", expand=True, padx=3)
            value = ctk.CTkLabel(tile, text=init, font=f(17, "bold"), text_color=TEXT, anchor="w")
            value.pack(fill="x", padx=12, pady=(6, 0))
            ctk.CTkLabel(tile, text=caption, font=f(11), text_color=DIM, anchor="w").pack(
                fill="x", padx=12, pady=(0, 6))
            self.stat_values[key] = value

        # ---------- 右：参数 ----------
        self.param_card = self._card(body)
        self.param_card.pack(side="right", fill="y")
        self.param_card.configure(width=406)
        self.param_card.pack_propagate(False)
        self._card_header(self.param_card, "参数调节", "改动即时生效")

        params = ctk.CTkFrame(self.param_card, fg_color="transparent")
        params.pack(fill="both", expand=True, padx=16, pady=(6, 4))

        self._add_slider(params, "threshold", "按钮识别阈值", "0.85", 0.50, 0.99)
        self._add_slider(params, "check_interval", "识别间隔", "0.40 s", 0.10, 2.00)
        self._add_slider(params, "click_jitter", "点击随机偏移", "6 px", 0.0, 30.0)
        self._add_slider(params, "cooldown_jitter", "冷却随机抖动", "15 %", 0.0, 0.5)
        self._add_slider(params, "click_cooldown", "入口点击冷却", "3.0 s", 1.0, 10.0)

        ctk.CTkFrame(params, height=1, fg_color=LINE).pack(fill="x", pady=(2, 6))
        self._add_switch(params, "auto_activate", "窗口失焦自动切回前台")
        self._add_switch(params, "corner_failsafe", "鼠标甩左上角急停")

    def _build_footer(self, parent):
        footer = ctk.CTkFrame(parent, fg_color="transparent", height=172)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        footer.pack_propagate(False)

        # 模板卡
        tpl_card = self._card(footer)
        tpl_card.pack(side="left", fill="both", expand=True, padx=(0, 12))
        tpl_card.pack_propagate(False)
        self._card_header(tpl_card, "入口按钮模板", "任一命中即点击")

        tiles = ctk.CTkFrame(tpl_card, fg_color="transparent")
        tiles.pack(fill="x", padx=10, pady=(2, 8))
        for key, label in TEMPLATE_LABELS.items():
            tile = ctk.CTkFrame(tiles, fg_color="#101720", corner_radius=10,
                                border_width=1, border_color=LINE)
            tile.pack(side="left", fill="x", expand=True, padx=3)
            thumb = ctk.CTkLabel(tile, text="未采集", font=f(11), text_color="#4b5a70",
                                 width=104, height=58, fg_color="#0c1219", corner_radius=7)
            thumb.pack(side="left", padx=10, pady=10)

            meta = ctk.CTkFrame(tile, fg_color="transparent")
            meta.pack(side="left", fill="both", expand=True)
            ctk.CTkLabel(meta, text=label, font=f(12, "bold"), text_color="#dbe6f4",
                         anchor="w").pack(fill="x", pady=(2, 0))
            ctk.CTkLabel(meta, text=f"{key}.png", font=f(10), text_color=DIM,
                         anchor="w").pack(fill="x")
            score = ctk.CTkLabel(meta, text="尚未采集", font=f(10), text_color=DIM, anchor="w")
            score.pack(fill="x", pady=(0, 2))

            ctk.CTkButton(tile, text="采集", width=54, height=26, corner_radius=7, font=f(11),
                          fg_color="#17222f", hover_color="#1e2c3d", text_color=MUTED,
                          border_width=1, border_color=LINE,
                          command=lambda k=key: self._capture_template(k)).pack(side="right", padx=10)

            self.template_labels[key] = {"thumb": thumb, "score": score}

        # 控制卡
        ctrl_card = self._card(footer)
        ctrl_card.pack(side="right", fill="y")
        ctrl_card.configure(width=406)
        ctrl_card.pack_propagate(False)
        header = self._card_header(ctrl_card, "运行控制", "窗口已连接")
        self.ctrl_hint = header.winfo_children()[-1]

        row = ctk.CTkFrame(ctrl_card, fg_color="transparent")
        row.pack(fill="both", expand=True, padx=12, pady=(4, 12))

        ctk.CTkButton(row, text="保存配置", width=92, height=58, corner_radius=10, font=f(12),
                      fg_color="#101720", hover_color="#182231", text_color=MUTED,
                      border_width=1, border_color=LINE,
                      command=self._save_config).pack(side="left", padx=(0, 10))

        self.main_button = ctk.CTkButton(
            row, text="▶  开始", height=58, corner_radius=12, font=f(18, "bold"),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#04201a",
            command=self._toggle_run,
        )
        self.main_button.pack(side="left", fill="both", expand=True)

    # ==================================================================
    # 页面 2：连点连摁
    # ==================================================================
    def _build_page_clicker(self):
        self._ck_building = True
        page = self.pages["clicker"]
        wrap = ctk.CTkFrame(page, fg_color="transparent")
        wrap.pack(fill="both", expand=True, pady=(10, 0))

        # 左：参数 + 大按钮
        card = self._card(wrap)
        card.pack(side="left", fill="both", expand=True, padx=(0, 12))
        self._card_header(card, "鼠标连点", "只点，不移鼠标——指哪打哪，位置你自己控")

        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=16, pady=(10, 12))

        row = self._field_row(body, "鼠标按键")
        self.ck_button = ctk.CTkSegmentedButton(
            row, values=["左键", "中键", "右键"], font=f(12), height=32, corner_radius=7, width=270,
            selected_color="#1d4b40", selected_hover_color="#246055",
            unselected_color=CARD, unselected_hover_color="#1e2836", text_color=TEXT,
            command=lambda _v: self._refresh_ck_banner())
        self.ck_button.pack(side="left")
        self.ck_button.set("左键")

        row = self._field_row(body, "点击速度", "默认 20 次/秒")
        self.ck_rate = ctk.CTkSegmentedButton(
            row, values=["10 次/秒", "20 次/秒", "50 次/秒", "100 次/秒", "自定义"],
            font=f(11), height=30, corner_radius=7, width=430,
            selected_color="#1d4b40", selected_hover_color="#246055",
            unselected_color=CARD, unselected_hover_color="#1e2836", text_color=TEXT,
            command=self._on_rate_change)
        self.ck_rate.pack(side="left")
        self.ck_rate.set("20 次/秒")

        row = self._field_row(body, "间隔", "毫秒；改了档位自动跟着变")
        self.ck_interval = self._entry(row, "50", 90)
        self.ck_interval.pack(side="left")
        ctk.CTkLabel(row, text="毫秒", font=f(11), text_color=DIM).pack(side="left", padx=(6, 0))
        self.ck_rate_hint = ctk.CTkLabel(row, text="每秒 20 次", font=f(11), text_color=ACCENT)
        self.ck_rate_hint.pack(side="left", padx=(12, 0))
        self.ck_interval.bind("<KeyRelease>", lambda _e: self._on_interval_typed())

        row = self._field_row(body, "启停热键", "点「录制新热键…」，按下想要的键就行")
        self.ck_hotkey = ctk.CTkOptionMenu(
            row, values=["F9", "F8", "F10", "Shift + Z", "鼠标左键", "录制新热键…"],
            width=170, height=30, corner_radius=7, font=f(12),
            fg_color=CARD, button_color=CARD, button_hover_color="#222c3a",
            dropdown_fg_color=PANEL2, text_color=TEXT, dropdown_font=f(12),
            command=self._on_ck_hotkey)
        self.ck_hotkey.pack(side="left")
        self.ck_hotkey.set("F9")
        ctk.CTkLabel(row, text="鼠标左键 = 点一下开、再点一下关", font=f(10),
                     text_color=DIM).pack(side="left", padx=(10, 0))

        # 大横幅：主控制入口
        self.ck_banner = ctk.CTkButton(
            body, text="按 F9 开始 左键连点", height=64, corner_radius=12, font=f(17, "bold"),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#04201a",
            command=lambda: self._toggle_clicker("ui"))
        self.ck_banner.pack(fill="x", pady=(18, 6))
        ctk.CTkLabel(body, text="不移动鼠标；停止/急停都会自动松开按键，不会卡键",
                     font=f(11), text_color=DIM).pack(fill="x")

        # 高级（默认收起）
        self.ck_adv_btn = ctk.CTkButton(
            body, text="▸ 高级：连摁 / 长按 / 按压时长 / 重复次数", height=30, anchor="w",
            fg_color="transparent", hover_color="#1a2432", text_color=MUTED, font=f(11),
            command=self._toggle_ck_adv)
        self.ck_adv_btn.pack(fill="x", pady=(14, 0))

        self.ck_adv = ctk.CTkFrame(body, fg_color="#121a24", corner_radius=9,
                                   border_width=1, border_color="#1f2836")
        adv = ctk.CTkFrame(self.ck_adv, fg_color="transparent")
        adv.pack(fill="x", padx=12, pady=6)
        adv.grid_columnconfigure(0, weight=1)
        adv.grid_columnconfigure(1, weight=1)

        def add_entry_cell(row, col, label, value, width=76, unit="毫秒"):
            box = ctk.CTkFrame(adv, fg_color="transparent")
            box.grid(row=row, column=col, sticky="w", pady=2)
            ctk.CTkLabel(box, text=label, font=f(11), text_color="#c6d3e6",
                         width=72, anchor="w").pack(side="left")
            widget = self._entry(box, value, width)
            widget.pack(side="left")
            ctk.CTkLabel(box, text=unit, font=f(10), text_color=DIM).pack(side="left", padx=(5, 0))
            return widget

        mode_row = ctk.CTkFrame(adv, fg_color="transparent")
        mode_row.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ctk.CTkLabel(mode_row, text="模式", font=f(11), text_color="#c6d3e6",
                     width=72, anchor="w").pack(side="left")
        self.ck_mode = ctk.CTkSegmentedButton(
            mode_row, values=["连点", "连摁", "长按"], font=f(11), height=28, corner_radius=7, width=210,
            selected_color="#1d4b40", selected_hover_color="#246055",
            unselected_color=CARD, unselected_hover_color="#1e2836", text_color=TEXT,
            command=self._on_clicker_mode)
        self.ck_mode.pack(side="left")
        self.ck_mode.set("连点")
        self.ck_mode_hint = ctk.CTkLabel(mode_row, text="切到连摁/长按才需要调下面的时长", font=f(10),
                                         text_color=DIM)
        self.ck_mode_hint.pack(side="left", padx=(10, 0))

        self.ck_press = add_entry_cell(1, 0, "按压时长", "5")
        self.ck_hold = add_entry_cell(1, 1, "按住时长", "300")
        self.ck_repeat = add_entry_cell(2, 0, "重复次数", "0", unit="次（0=一直）")
        self.ck_max = add_entry_cell(2, 1, "最长时长", "0", unit="秒（0=不限）")
        self.ck_delay = add_entry_cell(3, 0, "启动延迟", "0")

        switch_row = ctk.CTkFrame(adv, fg_color="transparent")
        switch_row.grid(row=4, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.ck_require = ctk.CTkSwitch(
            switch_row, text="只在游戏窗口前台时连点（防误点桌面）", font=f(11), text_color=MUTED,
            progress_color=ACCENT, fg_color="#2b394d", button_color="#e9f6f3",
            width=42, switch_width=38, switch_height=19)
        self.ck_require.pack(side="left")
        self.ck_require.select()

        self.ck_guide = ctk.CTkFrame(body, fg_color="#121a24", corner_radius=9,
                                     border_width=1, border_color="#1f2836")
        self.ck_guide.pack(fill="x", pady=(14, 0))
        ctk.CTkLabel(self.ck_guide,
                     text="怎么用：1 选按键和速度 → 2 按 F9 开始 → 3 鼠标自己动，再按 F9 停止",
                     font=f(11), text_color="#c6d3e6", anchor="w").pack(fill="x", padx=12, pady=(8, 2))
        ctk.CTkLabel(self.ck_guide,
                     text="F12 随时急停；停止/急停都会自动松开鼠标键，不会卡键",
                     font=f(10), text_color=DIM, anchor="w").pack(fill="x", padx=12, pady=(0, 8))

        # 右：运行状态
        run_card = self._card(wrap)
        run_card.pack(side="right", fill="y")
        run_card.configure(width=340)
        run_card.pack_propagate(False)
        self._card_header(run_card, "运行", "F12 一键急停")

        self.ck_state_label = ctk.CTkLabel(run_card, text="待机中", font=f(20, "bold"),
                                           text_color=TEXT, anchor="w")
        self.ck_state_label.pack(fill="x", padx=16, pady=(10, 0))
        ctk.CTkLabel(run_card, text="位置 = 当前光标；不会移动鼠标", font=f(11),
                     text_color=DIM, anchor="w").pack(fill="x", padx=16, pady=(0, 8))

        stats = ctk.CTkFrame(run_card, fg_color="transparent")
        stats.pack(fill="x", padx=12)
        self.ck_stats = {}
        for key, caption in (("count", "已点次数"), ("elapsed", "已用时"), ("rate", "实际频率")):
            tile = ctk.CTkFrame(stats, fg_color=CARD, corner_radius=9, border_width=1,
                                border_color="#1f2836")
            tile.pack(side="left", fill="x", expand=True, padx=3)
            value = ctk.CTkLabel(tile, text="0", font=f(16, "bold"), text_color=TEXT, anchor="w")
            value.pack(fill="x", padx=10, pady=(6, 0))
            ctk.CTkLabel(tile, text=caption, font=f(10), text_color=DIM, anchor="w").pack(
                fill="x", padx=10, pady=(0, 6))
            self.ck_stats[key] = value

        tips = ctk.CTkFrame(run_card, fg_color="#121a24", corner_radius=9,
                            border_width=1, border_color="#1f2836")
        tips.pack(fill="x", padx=14, pady=(14, 0))
        for text in (
            "· 手控鼠标，连点只负责按，指哪打哪",
            "· 100 次/秒 对部分游戏偏高，20 次/秒更稳",
            "· 也可以直接点上面的大按钮开始/停止",
        ):
            ctk.CTkLabel(tips, text=text, font=f(10), text_color=MUTED, anchor="w",
                         wraplength=290, justify="left").pack(fill="x", padx=10, pady=2)

        self.ck_summary = ctk.CTkLabel(run_card, text="", font=f(11), text_color="#c6d3e6",
                                        anchor="w", justify="left", wraplength=300)
        self.ck_summary.pack(fill="x", padx=16, pady=(14, 0))

        keys = ctk.CTkFrame(run_card, fg_color="#121a24", corner_radius=9,
                            border_width=1, border_color="#1f2836")
        keys.pack(fill="x", padx=14, pady=(16, 0))
        ctk.CTkLabel(keys, text="快捷键", font=f(11, "bold"), text_color="#c6d3e6",
                     anchor="w").pack(fill="x", padx=10, pady=(7, 2))
        self.ck_shortcut_labels = {}
        for key, caption in (("clicker_toggle", "连点开/关"),
                             ("macro_record", "开始/停止录制"),
                             ("macro_play", "回放宏"),
                             ("pause_resume", "暂停/继续"),
                             ("emergency_stop", "急停（松键）")):
            line = ctk.CTkFrame(keys, fg_color="transparent")
            line.pack(fill="x", padx=10, pady=1)
            label = ctk.CTkLabel(line, text="—", font=f(10, "bold"), text_color=ACCENT,
                                 width=86, anchor="w")
            label.pack(side="left")
            ctk.CTkLabel(line, text=caption, font=f(10), text_color=MUTED,
                         anchor="w").pack(side="left")
            self.ck_shortcut_labels[key] = label
        ctk.CTkLabel(keys, text="", font=f(2)).pack(pady=2)

        ctk.CTkLabel(run_card, text="提示：连点不会切换窗口；需要前台保护就在高级里打开",
                     font=f(10), text_color=DIM, anchor="w", wraplength=300).pack(
            side="bottom", fill="x", padx=16, pady=12)
        self._ck_building = False
        self._toggle_ck_adv()   # 默认展开高级：连摁/长按就在眼前，页面也不空

    # ---- 连点页交互 ----
    def _toggle_ck_adv(self):
        if self.ck_adv.winfo_manager():
            self.ck_adv.pack_forget()
            self.ck_adv_btn.configure(text="▸ 高级：连摁 / 长按 / 按压时长 / 重复次数")
        else:
            self.ck_adv.pack(fill="x", pady=(6, 0), before=self.ck_guide)
            self.ck_adv_btn.configure(text="▾ 高级：连摁 / 长按 / 按压时长 / 重复次数")

    def _on_clicker_mode(self, value: str):
        hold_mode = value == "长按"
        # 长按下没有"按住多久 / 点几次"的概念，直接灰掉，别让人对着没用的输入框发呆
        for widget in (self.ck_hold, self.ck_repeat):
            try:
                widget.configure(state="disabled" if hold_mode else "normal",
                                 fg_color="#0a0f16" if hold_mode else "#0f151d")
            except Exception:
                pass
        if hasattr(self, "ck_mode_hint"):
            self.ck_mode_hint.configure(
                text="长按：按下去就不松，按停止热键才松" if hold_mode
                else "切到连摁/长按才需要调下面的时长")
        self._refresh_ck_banner()

    def _on_rate_change(self, value: str):
        if getattr(self, "_ck_syncing", False) or getattr(self, "_ck_building", False):
            return
        if not hasattr(self, "ck_interval"):
            return
        if value == "自定义":
            self.ck_interval.focus_set()
            return
        try:
            rate = int(value.split(" ")[0])
            ms = max(5, int(round(1000 / rate)))
        except Exception:
            return
        self._ck_syncing = True
        self._set_entry(self.ck_interval, ms)
        self._ck_syncing = False
        self._on_interval_typed()

    def _on_interval_typed(self):
        try:
            ms = int(float(self.ck_interval.get().strip()))
        except Exception:
            self.ck_rate_hint.configure(text="填个数字，比如 50")
            return
        ms = max(5, ms)
        rate = 1000.0 / ms
        self.ck_rate_hint.configure(text=f"每秒 {rate:.0f} 次")
        if getattr(self, "_ck_syncing", False):
            return
        preset = {100: "10 次/秒", 50: "20 次/秒", 20: "50 次/秒", 10: "100 次/秒"}.get(ms)
        self._ck_syncing = True
        self.ck_rate.set(preset or "自定义")
        self._ck_syncing = False
        self._refresh_ck_banner()   # 摘要里的速度跟着变

    def _ck_hotkey_display(self) -> str:
        combo = str(getattr(self, "_ck_combo", "f9")).lower()
        if combo == "mouse_left":
            return "鼠标左键"
        return _hk_pretty(combo)

    def _on_ck_hotkey(self, value: str):
        if getattr(self, "_ck_syncing", False) or getattr(self, "_ck_building", False):
            return
        if value == "录制新热键…":
            self._start_hotkey_record("clicker_toggle")
            return
        combo = {"F9": "f9", "F8": "f8", "F10": "f10",
                 "Shift + Z": "shift+z", "鼠标左键": "mouse_left"}.get(value)
        if combo:
            self._apply_clicker_hotkey(combo)

    def _apply_clicker_hotkey(self, combo: str):
        self._apply_hotkey("clicker_toggle", combo)

    def _sync_ck_hotkey_widget(self):
        self._ck_syncing = True
        self.ck_hotkey.set(self._ck_hotkey_display())
        self._ck_syncing = False

    def _refresh_ck_banner(self):
        if not hasattr(self, "ck_banner"):
            return
        key = self._ck_hotkey_display()
        mode = self.ck_mode.get()
        button = self.ck_button.get()
        running = self.clicker.running
        if running:
            if mode == "长按":
                text = f"■ 按住不放中 · 按 {key} 松开"
            else:
                text = f"■ 正在{mode} · 按 {key} 停止"
            fg, hover, tc = DANGER, DANGER_HOVER, "#ffffff"
        else:
            if mode == "长按":
                text = f"按 {key} 按住 {button}，再按一次松开"
            elif getattr(self, "_ck_combo", "f9") == "mouse_left":
                text = f"点一下鼠标左键 开始 {button}{mode}"
            else:
                text = f"按 {key} 开始 {button}{mode}"
            fg, hover, tc = ACCENT, ACCENT_HOVER, "#04201a"
        self.ck_banner.configure(text=text, fg_color=fg, hover_color=hover, text_color=tc)
        if hasattr(self, "ck_summary"):
            try:
                press = int(float(self.ck_press.get()))
            except Exception:
                press = 5
            if mode == "长按":
                body = f"当前：{self.ck_button.get()} · 按住不放，停止才松"
            else:
                body = f"当前：{self.ck_button.get()} · {self.ck_rate_hint.cget('text')} · 按压 {press}ms"
            self.ck_summary.configure(
                text=(f"{body}\n热键：{key} · 前台保护：{'开' if self.ck_require.get() else '关'}"))
        if hasattr(self, "ck_state_label"):
            label = "长按中（按住）" if running and mode == "长按" else (f"连点中 · {mode}" if running else "待机中")
            self.ck_state_label.configure(text=label, text_color=ACCENT if running else TEXT)

    # ==================================================================
    # 页面 3：宏录制
    # ==================================================================
    def _build_page_macro(self):
        page = self.pages["macro"]
        wrap = ctk.CTkFrame(page, fg_color="transparent")
        wrap.pack(fill="both", expand=True, pady=(10, 0))

        top = self._card(wrap)
        top.pack(fill="x")
        top.configure(height=108)
        top.pack_propagate(False)
        self._card_header(top, "宏录制与回放", "录制时按 F10 开始/停止；回放 F11；坐标按客户区相对保存")

        bar = ctk.CTkFrame(top, fg_color="transparent")
        bar.pack(fill="x", padx=14, pady=(6, 10))
        ctk.CTkLabel(bar, text="宏名称", font=f(12), text_color=MUTED).pack(side="left")
        self.macro_name = self._entry(bar, time.strftime("宏_%m%d_%H%M"), 220)
        self.macro_name.pack(side="left", padx=(8, 12))

        self.macro_record_btn = ctk.CTkButton(
            bar, text="●  开始录制（F10）", width=150, height=34, corner_radius=8, font=f(12, "bold"),
            fg_color="#6d2436", hover_color="#83293f", text_color="#ffe9ee",
            command=self._toggle_record,
        )
        self.macro_record_btn.pack(side="left", padx=(0, 8))

        self.macro_play_btn = ctk.CTkButton(
            bar, text="▶  回放选中宏（F11）", width=150, height=34, corner_radius=8, font=f(12, "bold"),
            fg_color="#17352e", hover_color="#1c473c", text_color=ACCENT,
            border_width=1, border_color="#2a5a4f",
            command=self._toggle_play_macro,
        )
        self.macro_play_btn.pack(side="left", padx=(0, 8))

        ctk.CTkButton(bar, text="刷新", width=64, height=34, corner_radius=8, font=f(12),
                      fg_color="#101720", hover_color="#182231", text_color=MUTED,
                      border_width=1, border_color=LINE,
                      command=self._refresh_macro_list).pack(side="left")
        ctk.CTkButton(bar, text="打开目录", width=80, height=34, corner_radius=8, font=f(12),
                      fg_color="#101720", hover_color="#182231", text_color=MUTED,
                      border_width=1, border_color=LINE,
                      command=lambda: os.startfile(macro_module.macro_dir())).pack(side="left", padx=(8, 0))

        self.macro_status = ctk.CTkLabel(bar, text="就绪", font=f(11), text_color=DIM)
        self.macro_status.pack(side="right")

        # 列表
        list_card = self._card(wrap)
        list_card.pack(fill="both", expand=True, pady=(10, 0))
        head = self._card_header(list_card, "宏列表", "点一行选中，双击直接回放")
        ctk.CTkLabel(head, text="客户区相对坐标", font=f(10), text_color=DIM).pack(side="right")

        cols = ctk.CTkFrame(list_card, fg_color="transparent")
        cols.pack(fill="x", padx=16, pady=(4, 0))
        ctk.CTkLabel(cols, text="名称", font=f(11), text_color=DIM, width=260,
                     anchor="w").pack(side="left", padx=(4, 4))
        for text, width in (("步数", 80), ("时长", 90), ("创建时间", 150)):
            ctk.CTkLabel(cols, text=text, font=f(11), text_color=DIM, width=width,
                         anchor="center").pack(side="left", padx=4)
        ctk.CTkFrame(cols, fg_color="transparent", height=1).pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(cols, text="操作", font=f(11), text_color=DIM, width=130,
                     anchor="center").pack(side="right", padx=(0, 4))

        self.macro_list = ctk.CTkScrollableFrame(list_card, fg_color="transparent")
        self.macro_list.pack(fill="both", expand=True, padx=10, pady=(4, 10))

        self.macro_empty = ctk.CTkLabel(self.macro_list, text="还没有宏文件，点上面的「开始录制」录一个",
                                        font=f(12), text_color=DIM)
        self.macro_empty.pack(pady=60)

    def _refresh_macro_list(self):
        for child in list(self.macro_list.winfo_children()):
            if child is not self.macro_empty:
                child.destroy()
        try:
            self.macro_empty.pack_forget()
        except Exception:
            pass

        items = macro_module.list_macros()
        self.macro_rows = items
        if not items:
            self.macro_empty.pack(pady=60)
            self.selected_macro = None
            return

        for item in items:
            row = ctk.CTkFrame(self.macro_list, fg_color=CARD, corner_radius=9)
            row.pack(fill="x", pady=3, padx=2)
            selected = self.selected_macro and self.selected_macro.get("path") == item["path"]
            if selected:
                row.configure(fg_color="#17352e", border_width=1, border_color="#2a5a4f")

            bar = ctk.CTkFrame(row, fg_color="transparent")
            bar.pack(fill="x", padx=10, pady=8)

            name = ctk.CTkLabel(bar, text=item["name"], font=f(12, "bold"), text_color=TEXT,
                                anchor="w", width=260)
            name.pack(side="left")
            ctk.CTkLabel(bar, text=f"{item['steps']} 步", font=f(11), text_color=MUTED,
                         width=80).pack(side="left")
            seconds = item["duration_ms"] / 1000.0
            ctk.CTkLabel(bar, text=f"{seconds:.1f} 秒", font=f(11), text_color=MUTED,
                         width=90).pack(side="left")
            ctk.CTkLabel(bar, text=(item.get("created_at") or "")[:16].replace("T", " "),
                         font=f(11), text_color=DIM, width=150).pack(side="left")

            ctk.CTkButton(bar, text="删除", width=52, height=26, corner_radius=6, font=f(11),
                          fg_color="transparent", hover_color="#2b1620", text_color=DIM,
                          command=lambda it=item: self._delete_macro(it)).pack(side="right", padx=(6, 0))
            ctk.CTkButton(bar, text="回放", width=52, height=26, corner_radius=6, font=f(11),
                          fg_color="#17222f", hover_color="#1e2c3d", text_color=ACCENT,
                          border_width=1, border_color="#2a5a4f",
                          command=lambda it=item: self._play_macro(it)).pack(side="right")

            for widget in (row, bar, name):
                widget.bind("<Button-1>", lambda _e, it=item: self._select_macro(it))

    def _select_macro(self, item: dict):
        self.selected_macro = item
        self._refresh_macro_list()
        self.macro_status.configure(text=f"已选中：{item['name']}", text_color=MUTED)

    def _delete_macro(self, item: dict):
        if macro_module.delete_macro(item["path"]):
            self._log(f"已删除宏：{item['name']}")
            if self.selected_macro and self.selected_macro.get("path") == item["path"]:
                self.selected_macro = None
            self._refresh_macro_list()
        else:
            self._log("删除失败，文件可能被占用")

    def _toggle_record(self):
        if self.recorder and self.recorder.is_alive():
            self.recorder.stop()
            self._finish_record()
            return

        flags = dict(self.cfg.get("settings", {}).get("record_flags", {}))
        hwnd = None
        selected = self.window_menu.get()
        if selected and selected != AUTO_WINDOW:
            hwnd = window.find_window(selected)
            if not hwnd:
                self._log("选中的窗口没找到，录制将使用屏幕坐标")
        if not hwnd:
            self._log("未指定窗口，录制的是屏幕绝对坐标（游戏内可能不准）")

        max_steps = int(self.cfg.get("settings", {}).get("max_steps", 5000))
        self.recorder = macro_module.Recorder(hwnd=hwnd, flags=flags, max_steps=max_steps, log=logging.getLogger("app"))
        self.recorder.start()
        time.sleep(0.05)
        self.macro_record_btn.configure(text="■  停止录制（F10）", fg_color=DANGER,
                                        hover_color=DANGER_HOVER, text_color="#ffffff")
        self.macro_status.configure(text="录制中……按 F10 停止", text_color=WARN)

    def _finish_record(self):
        recorder = self.recorder
        self.macro_record_btn.configure(text="●  开始录制（F10）", fg_color="#6d2436",
                                        hover_color="#83293f", text_color="#ffe9ee")
        if not recorder or not recorder.events:
            self.macro_status.configure(text="没有录到动作", text_color=DIM)
            self._log("这次没有录到任何动作（录制项是不是都关了？）")
            self.recorder = None
            return
        name = self.macro_name.get().strip() or "宏"
        path = macro_module.save_macro(name, recorder)
        self._log(f"宏已保存：{os.path.basename(path)}（{len(recorder.events)} 步）")
        self.macro_status.configure(text=f"已保存 {len(recorder.events)} 步", text_color=ACCENT)
        self.recorder = None
        self._refresh_macro_list()

    # ------------------------------------------------------------------
    def _toggle_play_macro(self):
        if self.player and self.player.is_alive():
            self.player.stop()
            self.macro_play_btn.configure(text="▶  回放选中宏（F11）", fg_color="#17352e",
                                          text_color=ACCENT)
            self.macro_status.configure(text="已停止回放", text_color=DIM)
            return
        target = self.selected_macro
        if not target and self.macro_rows:
            target = self.macro_rows[0]
        if not target:
            self._log("还没有宏，先录一个")
            return
        self._play_macro(target)

    def _play_macro(self, item: dict):
        if self.player and self.player.is_alive():
            self._log("正在回放中，先按 F11 停止")
            return
        settings = self.cfg.get("settings", {})
        self.player = macro_module.Player(
            item["data"],
            speed=float(settings.get("speed", 1.0)),
            repeat=int(settings.get("repeat", 0)),
            round_wait_ms=int(settings.get("round_wait_ms", 0)),
            log=logging.getLogger("app"),
            on_round=lambda n: self.ui_events.put(("macro_round", n)),
            on_window_lost=str(settings.get("on_window_lost", "pause")),
        )
        self.selected_macro = item
        self.player.start()
        self.macro_play_btn.configure(text="■  停止回放（F11）", fg_color=DANGER,
                                      hover_color=DANGER_HOVER, text_color="#ffffff")
        self.macro_status.configure(text="回放中……", text_color=ACCENT)

    # ==================================================================
    # 页面 4：图色脚本
    # ==================================================================
    def _build_page_script(self):
        page = self.pages["script"]

        # ---------- 顶部工具条 ----------
        top = self._card(page)
        top.pack(fill="x", pady=(10, 0))
        top.configure(height=112)
        top.pack_propagate(False)
        self._card_header(top, "图色脚本", "找图 / 找色 / 点击 / 按键 / 等待 / 条件跳转 / 无条件跳转 / 多分支，列表式编辑")

        bar = ctk.CTkFrame(top, fg_color="transparent")
        bar.pack(fill="x", padx=14, pady=(4, 2))
        ctk.CTkLabel(bar, text="脚本", font=f(12), text_color=MUTED).pack(side="left")
        self.script_select = ctk.CTkOptionMenu(
            bar, values=["（新建脚本）"], width=210, height=30, corner_radius=7, font=f(12),
            fg_color=CARD, button_color=CARD, button_hover_color="#222c3a",
            dropdown_fg_color=PANEL2, text_color=TEXT, dropdown_font=f(12),
            command=self._on_script_select)
        self.script_select.pack(side="left", padx=(8, 8))

        for text, command, color in (
            ("新建", self._script_new, "#101720"),
            ("保存", self._script_save, "#17352e"),
            ("导入", self._script_import, "#101720"),
            ("导出", self._script_export, "#101720"),
            ("删除", self._script_delete, "#101720"),
        ):
            ctk.CTkButton(bar, text=text, width=58, height=30, corner_radius=7, font=f(12),
                          fg_color=color, hover_color="#222c3a",
                          text_color=(ACCENT if text == "保存" else MUTED),
                          border_width=1, border_color=LINE, command=command).pack(side="left", padx=(0, 6))

        # 路径要看"这个脚本到底存哪了"，所以单独一个入口，不塞进上面那排文件操作里
        self.script_path_btn = ctk.CTkButton(
            bar, text="查看路径", width=76, height=30, corner_radius=7, font=f(12),
            fg_color="#101720", hover_color="#222c3a", text_color=MUTED,
            border_width=1, border_color=LINE, command=self._toggle_script_path)
        self.script_path_btn.pack(side="left", padx=(0, 6))

        self.script_status = ctk.CTkLabel(bar, text="未运行", font=f(11), text_color=DIM)
        self.script_status.pack(side="right")

        bar2 = ctk.CTkFrame(top, fg_color="transparent")
        bar2.pack(fill="x", padx=14, pady=(6, 10))
        ctk.CTkLabel(bar2, text="循环", font=f(12), text_color=MUTED).pack(side="left")
        self.script_loop_mode = ctk.CTkSegmentedButton(bar2, values=["一直重复", "指定轮数"],
                                                       font=f(11), height=28, corner_radius=7,
                                                       selected_color="#1d4b40",
                                                       selected_hover_color="#246055",
                                                       unselected_color=CARD,
                                                       unselected_hover_color="#1e2836",
                                                       text_color=TEXT,
                                                       command=lambda v: self._sync_script_loop())
        self.script_loop_mode.pack(side="left", padx=(8, 10))
        self.script_loop_mode.set("一直重复")

        ctk.CTkLabel(bar2, text="轮数", font=f(11), text_color=DIM).pack(side="left")
        self.script_loop_count = self._entry(bar2, "1", 56)
        self.script_loop_count.pack(side="left", padx=(4, 10))
        ctk.CTkLabel(bar2, text="每轮间隔", font=f(11), text_color=DIM).pack(side="left")
        self.script_loop_interval = self._entry(bar2, "2000", 70)
        self.script_loop_interval.pack(side="left", padx=(4, 4))
        ctk.CTkLabel(bar2, text="ms", font=f(10), text_color=DIM).pack(side="left", padx=(0, 14))

        self.script_run_btn = ctk.CTkButton(
            bar2, text="▶  运行", width=96, height=32, corner_radius=8, font=f(12, "bold"),
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#04201a",
            command=lambda: self._script_start(False))
        self.script_run_btn.pack(side="left", padx=(0, 6))
        self.script_step_btn = ctk.CTkButton(
            bar2, text="⏭  单步", width=80, height=32, corner_radius=8, font=f(12),
            fg_color="#17352e", hover_color="#1c473c", text_color=ACCENT,
            border_width=1, border_color="#2a5a4f",
            command=lambda: self._script_start(True))
        self.script_step_btn.pack(side="left", padx=(0, 6))
        self.script_stop_btn = ctk.CTkButton(
            bar2, text="■  停止", width=80, height=32, corner_radius=8, font=f(12),
            fg_color="#101720", hover_color="#2b1620", text_color=MUTED,
            border_width=1, border_color=LINE, command=self._script_stop)
        self.script_stop_btn.pack(side="left")
        ctk.CTkButton(bar2, text="失败截图", width=76, height=32, corner_radius=8, font=f(11),
                      fg_color="#101720", hover_color="#1b2431", text_color=MUTED,
                      border_width=1, border_color=LINE,
                      command=self._open_fail_snapshot).pack(side="left", padx=(6, 0))

        self.script_hotkey_hint = ctk.CTkLabel(bar2, text="", font=f(10), text_color=DIM)
        self.script_hotkey_hint.pack(side="left", padx=(10, 0))

        # ---- 脚本真实保存路径条：默认收起，点「查看路径」插到循环栏上面 ----
        self.script_bar2 = bar2
        self.script_path_row = ctk.CTkFrame(top, fg_color=PANEL2, corner_radius=7,
                                            border_width=1, border_color=LINE)
        ctk.CTkLabel(self.script_path_row, text="保存路径", font=f(11),
                     text_color=DIM).pack(side="left", padx=(10, 8), pady=6)
        self.script_path_label = ctk.CTkLabel(self.script_path_row, text="尚未保存到本地",
                                              font=f(11), text_color=MUTED, anchor="w")
        self.script_path_label.pack(side="left", pady=6)
        self.script_copy_btn = ctk.CTkButton(
            self.script_path_row, text="复制完整路径", width=96, height=26, corner_radius=6,
            font=f(11), fg_color=CARD, hover_color="#222c3a", text_color=MUTED,
            border_width=1, border_color=LINE, command=self._copy_script_path)
        self.script_copy_btn.pack(side="right", padx=(8, 8), pady=5)

        # ---------- 主体：左列表 / 右参数 ----------
        body = ctk.CTkFrame(page, fg_color="transparent")
        body.pack(fill="both", expand=True, pady=(10, 0))

        # 先占右侧：Tk 的 pack 是按顺序分配空间的，固定宽度的一侧必须先占位。
        # 否则左边 expand 会先把宽度吃光，参数区被挤成 0 宽（窗口不宽时直接看不见）。
        right = self._card(body, 470)
        right.pack_propagate(False)
        right.pack(side="right", fill="y")
        self._card_header(right, "步骤参数", "改完直接生效")

        left = self._card(body)
        left.pack(side="left", fill="both", expand=True, padx=(0, 12))
        head = self._card_header(left, "步骤", "点一行选中；按住上下拖可排序；也可用 ↑ ↓ 微调")
        self.script_name_entry = self._entry(head, "新脚本", 150)
        self.script_name_entry.pack(side="right", padx=(6, 0))
        ctk.CTkLabel(head, text="脚本名", font=f(10), text_color=DIM).pack(side="right")

        add_bar = ctk.CTkFrame(left, fg_color="transparent")
        add_bar.pack(fill="x", padx=14, pady=(6, 2))
        # 类型表从 STEP_TYPES 来，别再手写一份——手写的那份漏过「持续按键」和「无条件跳转」
        self.step_type_menu = ctk.CTkOptionMenu(
            add_bar, values=list(script_module.STEP_TYPES.values()),
            width=110, height=28, corner_radius=7, font=f(11),
            fg_color=CARD, button_color=CARD, button_hover_color="#222c3a",
            dropdown_fg_color=PANEL2, text_color=TEXT, dropdown_font=f(11))
        self.step_type_menu.pack(side="left")
        ctk.CTkButton(add_bar, text="＋ 添加步骤", width=96, height=28, corner_radius=7, font=f(11),
                      fg_color="#17222f", hover_color="#1e2c3d", text_color="#6fa4ff",
                      border_width=1, border_color="#2e4a6b",
                      command=self._add_step).pack(side="left", padx=(8, 0))
        ctk.CTkLabel(add_bar, text="失败策略、重试次数在右侧设置", font=f(10),
                     text_color=DIM).pack(side="left", padx=(10, 0))

        self.step_list = ctk.CTkScrollableFrame(left, fg_color="transparent")
        self.step_list.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        self.step_empty = ctk.CTkLabel(
            self.step_list, font=f(12), text_color=DIM,
            text="还没有步骤。上面选一个类型，点「＋ 添加步骤」开始\n"
                 "典型流程：找图「再来一次」→ 点击上一步命中点 → 等画面稳定")
        self.step_empty.pack(pady=60)

        # ---- 画面（v1.6 P0-3）：所有坐标都能在图上看、点、拖 ----
        self.script_canvas = ui_canvas.ScreenCanvas(
            right, hwnd_getter=self._canvas_hwnd, width=450, max_height=300,
            mode="view", on_pick_point=self._canvas_point, on_pick_roi=self._canvas_roi,
            on_roi_moved=self._canvas_roi_moved)
        self.script_canvas.pack(fill="x", padx=10, pady=(2, 8))

        self.step_form = ctk.CTkScrollableFrame(right, fg_color="transparent")
        self.step_form.pack(fill="both", expand=True, padx=10, pady=(4, 10))

        self._refresh_script_files(autoload=True)
        self._render_step_form()

    # ------------------------------------------------------------------
    # 画面：取点 / 框区域 / 拖框微调（v1.6 P0-3）
    # ------------------------------------------------------------------
    def _canvas_hwnd(self):
        """画布看哪个窗口：跟顶栏选的一致；「自动」时返回 None（画面抓不到，提示改选）。"""
        try:
            selected = self.window_menu.get()
        except Exception:
            return None
        if selected and selected != AUTO_WINDOW:
            return window.find_window(selected)
        return None

    def _canvas_sync(self):
        """按当前步骤刷新画布：切模式 + 画标记（ROI 框 / 点击十字）。"""
        canvas = getattr(self, "script_canvas", None)
        if canvas is None:
            return
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            canvas.set_mode("view")
            canvas.set_marks([])
            return

        step = steps[self.selected_step]
        kind = step.get("type")
        marks = []
        roi = step.get("roi")
        if roi and len(roi) == 4:
            marks.append({"kind": "roi", "box": list(roi), "color": ACCENT,
                          "label": "识别区域"})

        if kind == "click":
            target = step.get("target", "last_match")
            if target == "coords":
                marks.append({"kind": "point", "xy": (step.get("x", 0), step.get("y", 0)),
                              "color": WARN})
                canvas.set_mode("point", "在画面上点一下 = 改点击位置")
            else:
                canvas.set_mode("view", "点的是「上一步命中框」里的锚点，锚点/偏移在右边调")
        elif kind in ("find_pic", "find_color"):
            canvas.set_mode("roi", "拖框圈识别区域")
        else:
            canvas.set_mode("view")

        # 找图 / 找色：若画布已抓图，跑一次「同款匹配」用于标注，不改判定
        if kind in ("find_pic", "find_color") and canvas.shot is not None:
            marks.extend(self._preview_match_marks(step, canvas.shot))

        canvas.set_marks(marks)

    def _preview_match_marks(self, step: dict, shot) -> list:
        """用当前画布截图跑一遍和真实执行一致的匹配，只产出标注 marks，不写任何数据。

        找图：复用 vision.auto_scales + find_best；命中画绿框 + 分数 + 坐标，
        未命中给橙色「未找到」提示。找色：标取色点 + 实际色值占比，命中/未命中分色。
        结果仅供展示，脚本判定仍以运行时的 script 引擎为准。
        """
        import numpy as np  # 本地导入：仅在标注时用，避免污染顶部 import

        marks: list = []
        kind = step.get("type")
        roi = step.get("roi")

        # ROI 裁剪，偏移量用于把「ROI 内坐标」换算回「客户区坐标」
        area = shot
        ox = oy = 0
        if roi and len(roi) == 4:
            area, ox, oy = vision.crop_region(shot, roi)

        if kind == "find_pic":
            templates = [t for t in (step.get("templates") or []) if t]
            if not templates:
                marks.append({"kind": "text", "xy": (8, 8), "color": WARN,
                              "label": "未找到：还没选模板"})
                return marks
            threshold = float(step.get("threshold", 0.88))
            scales = tuple(float(s) for s in (step.get("scales") or [1.0]))
            cur_w = shot.shape[1]
            best = None
            for tpl_path in templates:
                abs_path = _abs_template(tpl_path)
                if not abs_path:
                    continue
                tpl = vision.imread_unicode(abs_path)
                if tpl is None:
                    marks.append({"kind": "text", "xy": (8, 8), "color": WARN,
                                  "label": f"未找到：模板图读不到 {os.path.basename(tpl_path)}"})
                    return marks
                tpl_scales = vision.auto_scales(abs_path, cur_w, fallback=scales)
                found = vision.find_best(area, tpl, threshold=threshold, scales=tpl_scales)
                if not found:
                    continue
                cx, cy, w, h, score, _s = found
                cand = (cx + ox, cy + oy, w, h, score, tpl_path)
                if best is None or cand[4] > best[4]:
                    best = cand

            if best is None:
                marks.append({"kind": "text", "xy": (8, 8), "color": WARN,
                              "label": "未找到：当前画面没匹配到模板"})
                return marks

            cx, cy, w, h, score, tpl_path = best
            hit = score >= threshold
            color = ACCENT if hit else WARN
            x1, y1 = cx - w // 2, cy - h // 2
            marks.append({"kind": "roi", "box": [x1, y1, x1 + w, y1 + h],
                          "color": color,
                          "label": f"匹配 {score:.2f}{' ✓' if hit else ' 未达阈值'}"})
            marks.append({"kind": "text", "xy": (x1, y1 + h + 4),
                          "color": color,
                          "label": f"({cx}, {cy}) {os.path.basename(tpl_path)}"})
            return marks

        # find_color
        colors = [c for c in (step.get("colors") or []) if str(c).strip()]
        if not colors:
            marks.append({"kind": "text", "xy": (8, 8), "color": WARN,
                          "label": "未找到：还没设颜色"})
            return marks
        res = vision.find_color(area, colors,
                                tolerance=int(step.get("tolerance", 12)),
                                mode=str(step.get("mode", "ratio")),
                                min_ratio=float(step.get("min_ratio", 0.3)))
        cx, cy = res["cx"] + ox, res["cy"] + oy
        hit = bool(res.get("hit"))
        color = ACCENT if hit else WARN
        ratio = float(res.get("ratio", 0.0))
        color_name = str(res.get("color") or (colors[0] if colors else ""))
        marks.append({"kind": "point", "xy": (cx, cy), "color": color})
        marks.append({"kind": "text", "xy": (cx + 14, cy - 14), "color": color,
                      "label": f"{color_name} 占比{ratio * 100:.1f}% "
                               f"像素{res.get('count', 0)} {'✓命中' if hit else '✗未命中'}"})
        return marks

    def _canvas_point(self, cx: int, cy: int):
        """画布上点了一下：写进当前「点击」步骤的坐标。"""
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            return
        step = steps[self.selected_step]
        if step.get("type") != "click" or step.get("target") != "coords":
            return
        step["x"], step["y"] = int(cx), int(cy)
        for key, val in (("x", cx), ("y", cy)):
            widget = self.form_widgets.get(key)
            if widget is not None:
                self._set_entry(widget, val)
        self._refresh_step_list()
        self._highlight_step(self.selected_step)
        self._canvas_sync()
        self._log(f"点击点已设为 ({cx}, {cy})")

    def _canvas_roi(self, x1: int, y1: int, x2: int, y2: int):
        """画布上拖了一个框：写进当前找图/找色步骤的 ROI。"""
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            return
        step = steps[self.selected_step]
        if step.get("type") not in ("find_pic", "find_color"):
            return
        box = [int(x1), int(y1), int(x2), int(y2)]
        self._form_roi = list(box)
        step["roi"] = box
        self._refresh_step_list()
        self._highlight_step(self.selected_step)
        self._canvas_sync()
        self._log(f"识别区域已设为 {box}（{box[2] - box[0]}×{box[3] - box[1]}）")

    def _canvas_roi_moved(self, box):
        """在图上拖动已有 ROI 框之后回写。"""
        if not box:
            return
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            return
        step = steps[self.selected_step]
        box = [int(v) for v in box]
        self._form_roi = list(box)
        step["roi"] = box
        self._refresh_step_list()
        self._highlight_step(self.selected_step)
        self._canvas_sync()

    # ------------------------------------------------------------------
    # 脚本：文件与列表
    # ------------------------------------------------------------------
    def _refresh_script_files(self, autoload: bool = False):
        items = script_module.list_scripts()
        self.script_paths = {item["name"]: item["path"] for item in items}
        values = list(self.script_paths.keys()) or ["（新建脚本）"]
        self.script_select.configure(values=values)
        if self.script_path and os.path.exists(self.script_path):
            current = self.script.get("name") or os.path.basename(self.script_path)
            if current in values:
                self.script_select.set(current)
                return
        if not self.script.get("steps"):
            self.script_select.set(values[0])
            # 启动时自动打开最近用的那个：否则下拉框显示着脚本名、右边却空空如也
            if autoload and items:
                self._on_script_select(items[0]["name"])

    def _on_script_select(self, name: str):
        path = self.script_paths.get(name)
        if not path:
            return
        data = script_module.load_script(path)
        if not data:
            self._log(f"脚本读取失败：{name}")
            return
        self._collect_form_into_step()
        self.script_path = path
        self.script = data
        self.selected_step = -1
        self._apply_script_to_header()
        self._refresh_step_list()
        self._render_step_form()
        self._log(f"已打开脚本：{name}（{len(self.script.get('steps', []))} 步）")

    def _apply_script_to_header(self):
        self._set_entry(self.script_name_entry, self.script.get("name", "新脚本"))
        loop = self.script.get("loop", {}) or {}
        self.script_loop_mode.set("指定轮数" if str(loop.get("mode")) == "count" else "一直重复")
        self._set_entry(self.script_loop_count, loop.get("count", 1))
        self._set_entry(self.script_loop_interval, loop.get("interval_ms", 2000))
        self._refresh_script_path()

    def _sync_script_loop(self):
        if not hasattr(self, "script_loop_mode"):
            return
        mode = "count" if self.script_loop_mode.get() == "指定轮数" else "infinite"
        self.script.setdefault("loop", {})["mode"] = mode
        self.script["loop"]["count"] = self._num(self.script_loop_count, 1, int, 1)
        self.script["loop"]["interval_ms"] = self._num(self.script_loop_interval, 2000, int, 0)

    def _script_new(self):
        self._collect_form_into_step()
        self.script_path = None
        self.selected_step = -1
        self.script = {
            "version": 1,
            "name": "新脚本",
            "window": "",
            "loop": {"mode": "infinite", "count": 1, "interval_ms": 2000},
            "steps": [],
        }
        self._apply_script_to_header()
        self._refresh_step_list()
        self._render_step_form()
        self._refresh_script_files()
        self._log("已新建空白脚本，先加一个「找图」步骤试试")

    def _script_save(self):
        self._collect_form_into_step()
        name = self.script_name_entry.get().strip() or "新脚本"
        self.script["name"] = name
        self.script["window"] = "" if self.window_menu.get() == AUTO_WINDOW else self.window_menu.get()
        self._sync_script_loop()
        path = script_module.save_script(self.script, self.script_path)
        self.script_path = path
        self._refresh_script_files()
        self.script_select.set(name)
        self._refresh_script_path()
        self._log(f"脚本已保存：{os.path.basename(path)}（{len(self.script['steps'])} 步）")

    def _script_delete(self):
        if not self.script_path or not os.path.exists(self.script_path):
            self._log("当前脚本还没保存，没什么可删的")
            return
        name = os.path.basename(self.script_path)
        if script_module.delete_script(self.script_path):
            self._log(f"已删除脚本：{name}")
            self.script_path = None
            self.script = {"version": 1, "name": "新脚本", "window": "",
                           "loop": {"mode": "infinite", "count": 1, "interval_ms": 2000}, "steps": []}
            self.selected_step = -1
            self._apply_script_to_header()
            self._refresh_step_list()
            self._render_step_form()
            self._refresh_script_files()

    def _script_import(self):
        """从任意位置导入一个脚本 JSON：复制进 scripts/ 并直接打开。"""
        path = filedialog.askopenfilename(
            title="选择要导入的脚本",
            filetypes=[("脚本 JSON", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        data = script_module.load_script(path)
        if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
            self._log("导入失败：这不是合法脚本（要有一个 steps 列表）")
            return
        base_name = str(data.get("name") or os.path.splitext(os.path.basename(path))[0]).strip() or "导入的脚本"
        existing = {item["name"] for item in script_module.list_scripts()}
        name, index = base_name, 2
        while name in existing:
            name = f"{base_name} {index}"
            index += 1
        data["name"] = name
        data.setdefault("version", 1)
        data.setdefault("window", "")
        data.setdefault("loop", {"mode": "infinite", "count": 1, "interval_ms": 2000})
        safe = "".join(ch for ch in name if ch not in '\\/:*?"<>|').strip() or "脚本"
        folder = script_module.script_dir()
        target, index = os.path.join(folder, f"{safe}.json"), 2
        while os.path.exists(target):
            target = os.path.join(folder, f"{safe}_{index}.json")
            index += 1
        try:
            script_module.save_script(data, target)
        except Exception as exc:
            self._log(f"导入失败：{exc}")
            return
        self._collect_form_into_step()
        self.script_path, self.script = target, data
        self.selected_step = -1
        self._apply_script_to_header()
        self._refresh_step_list()
        self._render_step_form()
        self._refresh_script_files()
        self.script_select.set(name)
        self._log(f"已导入脚本：{name}（{len(data.get('steps', []))} 步）")

    def _script_export(self):
        """把当前脚本另存一份到用户选的位置，方便发给别人或备份。"""
        self._collect_form_into_step()
        if not self.script.get("steps"):
            self._log("当前没有步骤，没什么可导出的")
            return
        name = str(self.script.get("name") or "脚本")
        name = self.script_name_entry.get().strip() or name
        path = filedialog.asksaveasfilename(
            title="导出脚本", defaultextension=".json",
            initialfile=f"{name}.json",
            filetypes=[("脚本 JSON", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        self.script["name"] = name
        self._sync_script_loop()
        try:
            script_module.save_script(self.script, path)
        except Exception as exc:
            self._log(f"导出失败：{exc}")
            return
        self._log(f"已导出：{path}")

    # ---- 查看保存路径（v1.6.4）----
    def _toggle_script_path(self):
        row = getattr(self, "script_path_row", None)
        if row is None:
            return
        if row.winfo_manager():
            row.pack_forget()
            self.script_path_btn.configure(text="查看路径")
            return
        self._refresh_script_path()
        row.pack(fill="x", padx=14, pady=(0, 6), before=self.script_bar2)
        self.script_path_btn.configure(text="收起路径")

    def _refresh_script_path(self):
        """路径只认 self.script_path —— 它就是保存 / 导入真正写下去的那个文件。"""
        label = getattr(self, "script_path_label", None)
        if label is None:
            return
        path = self.script_path if (self.script_path and os.path.exists(self.script_path)) else ""
        self._script_path_full = path
        if not path:
            label.configure(text="尚未保存到本地", text_color=MUTED)
            self.script_copy_btn.configure(state="disabled")
            return
        label.configure(text=script_module.elide_path(path), text_color=TEXT)
        self.script_copy_btn.configure(state="normal")

    def _copy_script_path(self):
        path = getattr(self, "_script_path_full", "") or ""
        if not path:
            self._log("尚未保存到本地，没有可复制的路径")
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(path)
            self.update_idletasks()
        except Exception as exc:
            self._log(f"复制失败：{exc}")
            return
        self._log(f"已复制脚本路径：{path}")

    # ------------------------------------------------------------------
    # 脚本：步骤列表
    # ------------------------------------------------------------------
    def _refresh_step_list(self):
        for child in list(self.step_list.winfo_children()):
            if child is not self.step_empty:
                child.destroy()
        self.step_rows = []
        steps = self.script.get("steps", [])
        if not steps:
            self.step_empty.pack(pady=60)
            return
        self.step_empty.pack_forget()

        colors = {"find_pic": ("#2f6fe4", "#0f1c30"), "find_color": ("#b472ff", "#1b1330"),
                  "click": ("#2fd6b0", "#0f2a25"), "key": ("#ffb020", "#2a210f"),
                  "burst": ("#ff8a3d", "#2a1a0f"),
                  "wait": ("#8a97ac", "#1a2129"), "if": ("#ff7a90", "#2a141a"),
                  "goto": ("#e05cff", "#241030"), "branch": ("#4ad6ff", "#0f2530")}
        for index, step in enumerate(steps):
            kind = step.get("type", "")
            accent, bg = colors.get(kind, (MUTED, CARD))
            row = ctk.CTkFrame(self.step_list, fg_color=CARD, corner_radius=9,
                               height=54, border_width=1, border_color="#1c2634")
            row.pack(fill="x", pady=3, padx=2)

            # v1.6.5：行内不再预留插入线控件。拖动时只由 _drag_line 在行间缝隙画一条线，
            # 行本身保持原样（不空位、不高亮、不重排），视觉上只有"将要插入的位置"在动。

            stripe = ctk.CTkFrame(row, width=5, height=40, fg_color="transparent", corner_radius=2)
            stripe.pack(side="left", padx=(4, 0))

            num = ctk.CTkLabel(row, text=f"{index + 1:02d}", font=f(11, "bold"),
                               text_color=DIM, width=28)
            num.pack(side="left", padx=(6, 4))

            badge = ctk.CTkLabel(row, text=script_module.STEP_TYPES.get(kind, kind),
                                 font=f(10, "bold"), text_color=accent, fg_color=bg,
                                 corner_radius=5, width=52, height=20)
            badge.pack(side="left", padx=(0, 8))

            # 找图步骤直接显示模板缩略图：不用记文件名，一眼知道在找什么
            thumb_widget = None
            if kind == "find_pic":
                tpls = [t for t in (step.get("templates") or []) if t]
                thumb = _thumb_image(_abs_template(tpls[0]), 62, 34) if tpls else None
                if thumb:
                    thumb_widget = ctk.CTkLabel(row, text="", image=thumb, fg_color="#0a0f16",
                                                corner_radius=5, width=64, height=36)
                    thumb_widget.image = thumb
                else:
                    thumb_widget = ctk.CTkLabel(row, text="缺图", font=f(9), text_color="#8a5560",
                                                fg_color="#1a1218", corner_radius=5,
                                                width=64, height=36)
                thumb_widget.pack(side="left", padx=(0, 8))

            summary = ctk.CTkLabel(row, text=script_module.step_summary(step), font=f(11),
                                   text_color="#c6d3e6", anchor="w")
            summary.pack(side="left", fill="x", expand=True)

            result = ctk.CTkLabel(row, text="", font=f(10), text_color=DIM, width=96)
            result.pack(side="left", padx=(4, 6))

            for text, command in (("✕", lambda i=index: self._delete_step(i)),
                                  ("↓", lambda i=index: self._move_step(i, 1)),
                                  ("↑", lambda i=index: self._move_step(i, -1))):
                ctk.CTkButton(row, text=text, width=24, height=24, corner_radius=6, font=f(10),
                              fg_color="transparent", hover_color="#222c3a", text_color=DIM,
                              command=command).pack(side="right", padx=1)

            item = {"frame": row, "summary": summary, "result": result, "num": num,
                    "badge": badge, "stripe": stripe, "thumb": thumb_widget, "index": index}
            self.step_rows.append(item)
            self._bind_step_row(item, index)
        self._highlight_step(self.selected_step)

    def _bind_step_row(self, item: dict, index: int):
        widgets = [item["frame"], item["summary"], item["num"], item["badge"], item["result"]]
        if item.get("thumb") is not None:
            widgets.append(item["thumb"])
        for widget in widgets:
            widget.bind("<Button-1>", lambda e, i=index: self._on_step_press(e, i))
            widget.bind("<B1-Motion>", self._on_step_motion)
            widget.bind("<ButtonRelease-1>", self._on_step_release)
            widget.bind("<Enter>", lambda _e, it=item: self._on_step_enter(it))
            widget.bind("<Leave>", lambda _e, it=item: self._on_step_leave(it))

    # ---- 步骤列表：拖动排序（v1.6.5：按住即拖，只用插入线提示落点）----
    # 按下不动 = 单击选中；按下后位移超过 4px = 立刻开始拖动，不再长按等待。
    # 拖动过程中没有任何跟手元素：行不动、不空位、不重排，只有一条青线在行间跳。
    DRAG_START_PX = 4        # 位移超过这个值就认定"想拖"，防手抖
    DRAG_EDGE_PX = 42        # 指针离列表上下边缘这么近就开始自动滚动
    AUTO_SCROLL_MS = 40
    DRAG_LINE_H = 3          # 插入线高度：等于行间距（行 pady=3），细到不遮字

    def _on_step_press(self, event, index: int):
        # 按下先不选中：等松手确认没移动再选。
        # 拖动过程中右侧参数面板不跟着跳，也不会把没提交的编辑写到别的步骤上（v1.6.4 需求 7）。
        self._drag_src = index
        self._drag_active = False
        self._press_pos = (event.x_root, event.y_root)

    def _on_step_motion(self, event):
        if self._drag_src < 0:
            return
        if not self._drag_active:
            dx = abs(event.x_root - self._press_pos[0])
            dy = abs(event.y_root - self._press_pos[1])
            if max(dx, dy) <= self.DRAG_START_PX:
                return
            self._begin_drag(self._drag_src)
            if not self._drag_active:
                return
        # 只更新插入线和自动滚动：不移动任何控件，列表画面保持静止
        self._update_drop_index(event.y_root)
        self._update_auto_scroll(event.y_root)

    def _on_step_release(self, event):
        src = self._drag_src
        if self._drag_active:
            if self._pointer_in_list(event.x_root, event.y_root):
                self._update_drop_index(event.y_root)
                self._apply_drop()
            else:
                self._log("拖到列表外了，本次拖动取消，顺序不变")
        elif src >= 0:
            self._select_step(src)      # 没移动 → 仍然是一次单击选中
        self._cleanup_drag()
        self._drag_src = -1

    def _on_step_enter(self, item: dict):
        if self._drag_active:
            return
        item["frame"].configure(border_color="#2f4059")

    def _on_step_leave(self, item: dict):
        if self._drag_active:
            return
        self._restore_step_color(item)

    # ---- 插入线 / 自动滚动 ----

    def _begin_drag(self, index: int):
        if not (0 <= index < len(self.step_rows)):
            return
        self._drag_active = True
        self._drop_index = index
        # 只点亮插入线，源行原样留在原位（不做空位、不做浮层）
        self._mark_drop_target(index)
        self._log(f"正在拖动第 {index + 1} 步：拖到青色插入线处松手")

    def _ensure_drag_line(self):
        """唯一的插入线窗口（overrideredirect Toplevel，横跨列表宽度）。

        v1.6.5 之后没有跟手浮层了，这条线是拖动过程中**唯一**的视觉反馈：
        它画在行与行之间的缝隙里，不压住任何步骤文字。
        """
        if self._drag_line is not None:
            return
        try:
            line = Toplevel(self)
            line.withdraw()
            line.overrideredirect(True)
            line.configure(bg=ACCENT)
            try:
                line.attributes("-topmost", True)
            except Exception:
                pass
            self._drag_line = line
        except Exception:
            self._drag_line = None

    @staticmethod
    def _insert_line_y(tops: list[int], bottoms: list[int], at: int,
                       top: int, bottom: int, height: int = 3) -> int:
        """算出插入线的屏幕 y。

        at 是 0..n 的插入位置（"插到第 at 行之前"）。线要落在**行间缝隙**里：
        - 插到中间/开头：贴在第 at 行的上沿往上让出 height，正好占满 3px 的 pady 缝；
        - 插到末尾：紧接最后一行下沿；
        最后夹在列表可视区内，避免拖到边缘时线跑出容器。
        """
        if not tops:
            return max(top, min(top, bottom))
        if at >= len(tops):
            y = bottoms[-1]
        else:
            y = tops[max(0, at)] - height
        return max(top, min(y, max(top, bottom - height)))

    def _update_drag_line(self, at: int):
        self._ensure_drag_line()
        line = self._drag_line
        if line is None or not self.step_rows:
            return
        rows = self.step_rows
        try:
            left = self.step_list.winfo_rootx()
            top = self.step_list.winfo_rooty()
            width = max(40, self.step_list.winfo_width())
            bottom = top + self.step_list.winfo_height()
            tops = [item["frame"].winfo_rooty() for item in rows]
            bottoms = [item["frame"].winfo_rooty() + item["frame"].winfo_height()
                       for item in rows]
            y = self._insert_line_y(tops, bottoms, at, top, bottom, self.DRAG_LINE_H)
            line.geometry(f"{width}x{self.DRAG_LINE_H}+{left}+{y}")
            line.deiconify()
            line.lift()          # 保证盖在滚动容器边框之上，但不影响行内文字
        except Exception:
            pass

    def _destroy_drag_line(self):
        line, self._drag_line = self._drag_line, None
        if line is None:
            return
        try:
            line.destroy()
        except Exception:
            pass

    def _pointer_in_list(self, x: int, y: int) -> bool:
        """松手时指针还在列表范围内吗？在外面就取消，不改顺序。"""
        try:
            left = self.step_list.winfo_rootx()
            top = self.step_list.winfo_rooty()
            width, height = self.step_list.winfo_width(), self.step_list.winfo_height()
        except Exception:
            return True
        return (top - 6 <= y <= top + height + 6) and (left - 80 <= x <= left + width + 80)

    def _update_auto_scroll(self, pointer_y: int):
        try:
            top = self.step_list.winfo_rooty()
            bottom = top + self.step_list.winfo_height()
        except Exception:
            return
        direction = 0
        if pointer_y < top + self.DRAG_EDGE_PX:
            direction = -1
        elif pointer_y > bottom - self.DRAG_EDGE_PX:
            direction = 1
        if direction == self._auto_scroll_dir:
            return
        self._auto_scroll_dir = direction
        if direction and self._auto_scroll_id is None:
            self._auto_scroll_tick()

    def _auto_scroll_tick(self):
        self._auto_scroll_id = None
        if not self._drag_active or not self._auto_scroll_dir:
            return
        canvas = getattr(self.step_list, "_parent_canvas", None)
        if canvas is not None:
            try:
                before = canvas.yview()
                canvas.yview_scroll(self._auto_scroll_dir, "units")
                if canvas.yview() != before:
                    # 滚动后每行的屏幕坐标变了，插入位置要立刻重算，否则线会停住
                    self._update_drop_index(self.winfo_pointery())
            except Exception:
                pass
        if self._drag_active and self._auto_scroll_dir:
            self._auto_scroll_id = self.after(self.AUTO_SCROLL_MS, self._auto_scroll_tick)

    def _stop_auto_scroll(self):
        self._auto_scroll_dir = 0
        if self._auto_scroll_id is not None:
            try:
                self.after_cancel(self._auto_scroll_id)
            except Exception:
                pass
            self._auto_scroll_id = None

    def _mark_drop_target(self, at: int):
        """点亮插入位置：只移动那一根插入线，行本身一律不动。

        v1.6.5 起不再有"原位空位块 / 行内双线 / 跟手浮层"三套视觉，
        拖动时列表是静止的，用户只看到一条青线在缝隙间上下跳。
        """
        self._update_drag_line(at)

    def _update_drop_index(self, pointer_y: int):
        if not self._drag_active or not self.step_rows:
            return
        at = len(self.step_rows)
        for i, item in enumerate(self.step_rows):
            frame = item["frame"]
            if pointer_y < frame.winfo_rooty() + frame.winfo_height() / 2:
                at = i
                break
        at = max(0, min(at, len(self.step_rows)))
        if at != self._drop_index:
            self._drop_index = at
            self._mark_drop_target(at)

    @staticmethod
    def _drop_target(src: int, at: int, n: int) -> int:
        """把"插到第 at 行之前"换算成移除源行后的插入下标。

        at 是 0..n 的插入位置；源行被拿走之后，它后面的行都往前挪一格，
        所以 at 在源行之后时要减一。返回 0..n-1 的最终下标。
        """
        target = at - 1 if at > src else at
        return max(0, min(target, n - 1))

    def _apply_drop(self):
        src = self._drag_src
        at = self._drop_index
        steps = self.script.get("steps", [])
        if not (0 <= src < len(steps)):
            return
        target = self._drop_target(src, at, len(steps))
        if target == src:
            return
        self._collect_form_into_step()
        before = list(steps)
        moved = steps.pop(src)
        steps.insert(target, moved)
        fixed = self._remap_jump_targets(before, steps)
        self.selected_step = target
        self._refresh_step_list()
        self._render_step_form()
        msg = f"已把第 {src + 1} 步拖到第 {target + 1} 位"
        if fixed:
            msg += f"，同步更新 {fixed} 处跳转目标"
        self._log(msg)

    def _cleanup_drag(self):
        self._stop_auto_scroll()
        self._destroy_drag_line()
        self._drag_active = False
        for item in getattr(self, "step_rows", []):
            try:
                item["frame"].configure(border_width=1)
            except Exception:
                pass
        self._highlight_step(self.selected_step)

    def _remap_jump_targets(self, before: list, after: list) -> int:
        """步骤顺序/数量变了之后，把 if 的 goto、goto 的 target、分支的步号换算成新序号。

        这些字段存的是 1-based 步序号。重排或删除后不换算的话，跳转会落到别的
        步骤上，脚本逻辑就断了；换算之后仍然指向原来那一步，行为不变。
        目标步骤被删掉时退到它原来的位置（离它最近的那一步），不至于跳到不存在的地方。
        """
        n = len(before)
        if n == 0 or not after:
            return 0
        pos = {id(step): i for i, step in enumerate(after)}
        order: list[int | None] = []
        for i, step in enumerate(before):
            at = pos.get(id(step))
            order.append(at if at is not None else None)
        last = len(after) - 1

        def remap(container: dict, key: str) -> int:
            try:
                old = int(container.get(key, 0))
            except (TypeError, ValueError):
                return 0
            if not 1 <= old <= n:
                return 0
            new_at = order[old - 1]
            if new_at is None:
                new_at = min(old - 1, last)
            new = new_at + 1
            if new == old:
                return 0
            container[key] = new
            return 1

        fixed = 0
        for step in after:
            kind = step.get("type")
            if kind == "branch":
                fixed += remap(step, "else_goto")
                for case in step.get("cases") or []:
                    if isinstance(case, dict):
                        fixed += remap(case, "goto")
                continue
            key = "goto" if kind == "if" else ("target" if kind == "goto" else None)
            if key:
                fixed += remap(step, key)
        return fixed

    def _restore_step_color(self, item: dict):
        selected = item["index"] == self.selected_step
        item["frame"].configure(fg_color=CARD, border_width=1,
                                border_color="#2a5a4f" if selected else "#1c2634")

    def _highlight_step(self, index: int):
        for item in getattr(self, "step_rows", []):
            selected = item["index"] == index
            item["frame"].configure(fg_color=CARD,
                                    border_color="#2a5a4f" if selected else "#1c2634")
            item["stripe"].configure(fg_color=ACCENT if selected else "transparent")
            item["num"].configure(text_color="#04201a" if selected else DIM,
                                  fg_color=ACCENT if selected else "transparent")

    def _select_step(self, index: int):
        if index == self.selected_step:
            return
        self._collect_form_into_step()
        self.selected_step = index
        self._highlight_step(index)
        self._render_step_form()

    def _move_step(self, index: int, delta: int):
        steps = self.script.get("steps", [])
        target = index + delta
        if not (0 <= index < len(steps) and 0 <= target < len(steps)):
            return
        self._collect_form_into_step()
        before = list(steps)
        steps[index], steps[target] = steps[target], steps[index]
        fixed = self._remap_jump_targets(before, steps)
        self.selected_step = target
        self._refresh_step_list()
        self._render_step_form()
        if fixed:
            self._log(f"已同步更新 {fixed} 处跳转目标，逻辑仍指向原来那一步")

    def _delete_step(self, index: int):
        steps = self.script.get("steps", [])
        if not (0 <= index < len(steps)):
            return
        self._collect_form_into_step()
        before = list(steps)
        steps.pop(index)
        fixed = self._remap_jump_targets(before, steps)
        if self.selected_step >= len(steps):
            self.selected_step = len(steps) - 1
        self._refresh_step_list()
        self._render_step_form()
        msg = f"已删除第 {index + 1} 步"
        if fixed:
            msg += f"，同步更新 {fixed} 处跳转目标"
        self._log(msg)

    def _add_step(self):
        label = self.step_type_menu.get()
        reverse = {v: k for k, v in script_module.STEP_TYPES.items()}
        kind = reverse.get(label, "find_pic")
        step = script_module.default_step(kind, self.script.get("steps", []))
        self.script.setdefault("steps", []).append(step)
        self._collect_form_into_step()
        self.selected_step = len(self.script["steps"]) - 1
        self._refresh_step_list()
        self._render_step_form()
        self._log(f"已添加步骤：{label}")

    def _open_fail_snapshot(self):
        """打开最近一张失败截图；旁边那份同名 json 里有当时的分数和参数。"""
        path = script_module.latest_fail_snapshot()
        if not path:
            self._log("还没有失败截图：步骤真失败过才会存，位置是 logs/fail/")
            return
        try:
            os.startfile(path)          # noqa: S606 - 打开本地自己生成的 png
        except OSError as exc:
            self._log(f"打不开截图：{exc}")
            return
        self._log(f"失败截图：{os.path.basename(path)}")

    # ------------------------------------------------------------------
    # 脚本：参数表单
    # ------------------------------------------------------------------
    def _render_step_form(self):
        for child in list(self.step_form.winfo_children()):
            child.destroy()
        self.form_widgets = {}
        self.form_spec = {}
        self.form_maps = {}
        self._form_roi = None
        self._form_templates = []
        self.branch_rows = []
        self._branch_model_dirty = False
        self.jump_hint = None

        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            ctk.CTkLabel(self.step_form, text="左边选一个步骤，这里显示它的参数",
                         font=f(12), text_color=DIM).pack(pady=40)
            self._canvas_sync()
            return

        step = steps[self.selected_step]
        kind = step.get("type")
        self._form_roi = list(step.get("roi") or []) or None
        self._form_templates = list(step.get("templates") or [])

        ctk.CTkLabel(self.step_form,
                     text=f"第 {self.selected_step + 1} 步 · {script_module.STEP_TYPES.get(kind, kind)}",
                     font=f(14, "bold"), text_color=TEXT, anchor="w").pack(fill="x", padx=6, pady=(4, 8))

        if kind == "find_pic":
            self._form_template_picker(step)
            self._form_field_number("threshold", "识别阈值", step.get("threshold", 0.88), 0.5, 0.99)
            self._form_field_text("scales", "缩放尺度", ", ".join(str(s) for s in step.get("scales", [1.0])),
                                  hint="逗号分隔，例如 0.95, 1.0, 1.05")
            self._form_field_number("timeout_ms", "等待超时", step.get("timeout_ms", 3000), 0, 60000)
            self._form_roi_picker()
        elif kind == "find_color":
            self._form_field_text("colors", "颜色", ", ".join(str(c) for c in step.get("colors", [])),
                                  hint="#rrggbb，多个用逗号分隔")
            self._form_field_number("tolerance", "容差", step.get("tolerance", 12), 0, 255)
            self._form_field_option("mode", "判定方式", {"ratio": "按占比", "nearest": "有就命中"},
                                    step.get("mode", "ratio"), rerender=True)
            if step.get("mode", "ratio") == "ratio":
                self._form_field_number("min_ratio", "最小占比", step.get("min_ratio", 0.3), 0, 1)
            self._form_roi_picker()
        elif kind == "click":
            self._form_field_option("target", "点击目标",
                                    {"last_match": "上一步命中点", "coords": "固定坐标"},
                                    step.get("target", "last_match"), rerender=True)
            if step.get("target", "last_match") == "coords":
                self._form_field_number("x", "X（客户区）", step.get("x", 0), 0, 99999)
                self._form_field_number("y", "Y（客户区）", step.get("y", 0), 0, 99999)
                ctk.CTkLabel(self.step_form,
                             text="↑ 两种改法：直接在上面画面里点一下，或者手填数字",
                             font=f(10), text_color=ACCENT, anchor="w", wraplength=330,
                             justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))
            else:
                ctk.CTkLabel(self.step_form,
                             text="说明：点上一步「找图/找色」命中的框，具体点框里哪一点由下面的锚点和偏移决定",
                             font=f(10), text_color=DIM, anchor="w", wraplength=330,
                             justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))
            self._form_field_option("button", "鼠标按键",
                                    {"left": "左键", "right": "右键", "middle": "中键"},
                                    step.get("button", "left"))
            self._form_field_number("hold_ms", "按住时长 ms", step.get("hold_ms", 60), 20, 5000)
            if step.get("target", "last_match") == "last_match":
                self._form_field_number("anchor_x", "锚点 X（0~1）", step.get("anchor_x", 0.5), 0, 1)
                self._form_field_number("anchor_y", "锚点 Y（0~1）", step.get("anchor_y", 0.5), 0, 1)
                self._form_field_number("dx_pct", "按宽偏 %", step.get("dx_pct", 0), -2, 2)
                self._form_field_number("dy_pct", "按高偏 %", step.get("dy_pct", 0), -2, 2)
                self._form_field_number("dx_px", "按像素偏 X", step.get("dx_px", 0), -2000, 2000)
                self._form_field_number("dy_px", "按像素偏 Y", step.get("dy_px", 0), -2000, 2000)
                ctk.CTkLabel(self.step_form,
                             text=("说明：锚点 0.5 / 0.5 = 框正中心（不填就是老行为）；"
                                   "「按宽/高偏 %」相对框的宽高算，0.1 = 10%；"
                                   "像素偏移最后叠加，负数是往左/往上"),
                             font=f(10), text_color=DIM, anchor="w", wraplength=330,
                             justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))
        elif kind == "key":
            self._form_field_hotkey("key", "按键", step.get("key", "e"))
            self._form_field_number("hold_ms", "按住时长 ms", step.get("hold_ms", 60), 10, 5000)
            self._form_field_number("repeat", "连按次数", step.get("repeat", 1), 1, 200)
            self._form_field_number("interval_ms", "连按间隔 ms", step.get("interval_ms", 80), 0, 5000)
        elif kind == "burst":
            self._form_field_key_list("keys", "按键序列", step.get("keys", []))
            self._form_field_number("duration_ms", "持续时长 ms", step.get("duration_ms", 35000), 100, 600000)
            self._form_field_number("interval_ms", "每轮间隔 ms", step.get("interval_ms", 1000), 50, 60000)
            self._form_field_number("hold_ms", "单次按住 ms", step.get("hold_ms", 60), 10, 5000)
            ctk.CTkLabel(self.step_form,
                         text="说明：一直按到时长结束，期间每隔 N 毫秒把上面的键各按一遍。适合技能持续期间持续输出",
                         font=f(10), text_color=DIM, anchor="w", wraplength=330,
                         justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))
        elif kind == "wait":
            self._form_field_option("mode", "等待方式",
                                    {"fixed": "固定等待", "stable": "等画面稳定"},
                                    step.get("mode", "fixed"), rerender=True)
            if step.get("mode", "fixed") == "stable":
                self._form_field_number("stable_ms", "稳定持续 ms", step.get("stable_ms", 300), 50, 5000)
                self._form_field_number("timeout_ms", "稳定超时 ms", step.get("timeout_ms", 15000), 100, 600000)
                self._form_field_number("diff", "帧差阈值", step.get("diff", 8), 0, 60)
                ctk.CTkLabel(self.step_form,
                             text="说明：每 100ms 截一帧，连续两帧差异低于阈值并保持 N 毫秒，就算稳定",
                             font=f(10), text_color=DIM, anchor="w", wraplength=330,
                             justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))
            else:
                self._form_field_number("ms", "固定等待 ms", step.get("ms", 1000), 0, 600000)
        elif kind == "if":
            self._form_field_option("cond", "条件",
                                    {"found": "上次找图/找色命中", "not_found": "上次找图/找色没命中"},
                                    step.get("cond", "found"))
            self._form_field_number("goto", "跳到第几步", step.get("goto", 1), 1, 999)
            self._form_jump_hint()
        elif kind == "goto":
            self._form_field_number("target", "跳到第几步", step.get("target", 1), 1, 999)
            self._form_jump_hint()
            ctk.CTkLabel(self.step_form,
                         text="说明：不判条件，走到这一步直接跳。用来把流程接回开头，防止顺序跌进下一步",
                         font=f(10), text_color=DIM, anchor="w", wraplength=330,
                         justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))
        elif kind == "branch":
            self._form_field_number("timeout_ms", "等多久走 else", step.get("timeout_ms", 8000), 0, 600000)
            self._form_field_number("else_goto", "都没中跳到第几步", step.get("else_goto", 1), 1, 999)
            self._form_branch_cases(step)
            ctk.CTkLabel(self.step_form,
                         text=("说明：每轮从上到下试一遍，谁先命中就跳到它的步号；"
                               "全部没中、且等够了上面的时长，就跳到「都没中」那一步"),
                         font=f(10), text_color=DIM, anchor="w", wraplength=330,
                         justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))

        # 失败策略（所有步骤通用）
        ctk.CTkFrame(self.step_form, height=1, fg_color=LINE).pack(fill="x", padx=6, pady=10)
        self._form_field_option("on_fail", "失败时",
                                {"skip": "跳过继续", "retry": "重试", "pause": "暂停等我处理"},
                                step.get("on_fail", "skip"))
        self._form_field_number("retry", "重试次数", step.get("retry", 2), 1, 20)
        self._form_field_option("snapshot", "失败存截图",
                                {"auto": "自动（探测步骤不存）", "always": "总是存", "off": "不存"},
                                step.get("snapshot", "auto"))
        ctk.CTkLabel(self.step_form,
                     text=("说明：「自动」只跳过那种「后面紧跟一个条件跳转」的找图/找色——"
                           "没找到本来就是流程的一部分，存了全是噪声"),
                     font=f(10), text_color=DIM, anchor="w", wraplength=330,
                     justify="left").pack(fill="x", padx=(108, 6), pady=(0, 4))

        ctk.CTkButton(self.step_form, text="保存脚本", height=34, corner_radius=8, font=f(12, "bold"),
                      fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#04201a",
                      command=self._script_save).pack(fill="x", padx=6, pady=(16, 6))

        # 表单建好后，把这一步的框/点画到画面上（v1.6 P0-3）
        self._canvas_sync()

    # ---- 表单小部件 ----
    def _form_row(self, label: str, hint: str = ""):
        row = ctk.CTkFrame(self.step_form, fg_color="transparent")
        row.pack(fill="x", padx=6, pady=4)
        ctk.CTkLabel(row, text=label, font=f(12), text_color="#c6d3e6", width=96,
                     anchor="w").pack(side="left")
        if hint:
            ctk.CTkLabel(row, text=hint, font=f(10), text_color=DIM).pack(side="left", padx=(4, 0))
        return row

    def _form_field_text(self, key: str, label: str, value, hint: str = "", width: int = 220):
        row = self._form_row(label)
        entry = self._entry(row, str(value), width)
        entry.pack(side="left")
        entry.bind("<KeyRelease>", lambda _e: self._collect_form_into_step(light=True))
        self.form_widgets[key] = entry
        self.form_spec[key] = "text"
        if hint:
            ctk.CTkLabel(self.step_form, text=hint, font=f(10), text_color=DIM,
                         anchor="w").pack(fill="x", padx=(108, 6))

    def _form_jump_hint(self):
        """跳转目标越界时的红色提示（条件跳转 / 无条件跳转共用同一块地方）。"""
        self.jump_hint = ctk.CTkLabel(self.step_form, text="", font=f(10), text_color="#ff7a90",
                                      anchor="w", wraplength=330, justify="left")
        self.jump_hint.pack(fill="x", padx=(108, 6), pady=(0, 4))
        self._refresh_jump_hint()

    def _refresh_jump_hint(self):
        """参数一改就重算一次：目标步号不存在时立刻标红，不用等运行才发现。"""
        label = getattr(self, "jump_hint", None)
        if label is None:
            return
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            return
        text = script_module.jump_target_warning(steps[self.selected_step], len(steps))
        label.configure(text=("⚠ " + text) if text else "")

    def _form_field_number(self, key: str, label: str, value, low=None, high=None, width: int = 100):
        row = self._form_row(label)
        entry = self._entry(row, str(value), width)
        entry.pack(side="left")
        entry.bind("<KeyRelease>", lambda _e: self._collect_form_into_step(light=True))
        self.form_widgets[key] = entry
        self.form_spec[key] = ("number", low, high)

    def _form_field_option(self, key: str, label: str, mapping: dict, current, rerender: bool = False):
        row = self._form_row(label)
        reverse = {v: k for k, v in mapping.items()}

        def on_change(_value=None):
            self._collect_form_into_step()
            if rerender:
                # 延迟重建：正在执行的菜单回调里把自己的控件销毁掉容易出怪问题
                self.after(30, self._render_step_form)

        menu = ctk.CTkOptionMenu(row, values=list(mapping.values()), width=180, height=28,
                                 corner_radius=7, font=f(11), fg_color=CARD, button_color=CARD,
                                 button_hover_color="#222c3a", dropdown_fg_color=PANEL2,
                                 text_color=TEXT, dropdown_font=f(11),
                                 command=lambda v: on_change())
        menu.pack(side="left")
        menu.set(mapping.get(current, list(mapping.values())[0]))
        self.form_widgets[key] = menu
        self.form_spec[key] = "option"
        self.form_maps[key] = reverse

    # ---- 脚本步骤里的「按键」：一律只读 + 点一下录制，不让手打 ----
    def _form_field_hotkey(self, key: str, label: str, value):
        row = self._form_row(label)
        shown = _hk_compact(str(value)) if value else "未设置"
        entry = self._entry(row, shown, 132)
        entry._hk_readonly = True
        entry.configure(state="readonly")
        entry.pack(side="left")
        entry.bind("<Button-1>", lambda _e, k=key, w=entry: self._record_form_key(k, w))
        ctk.CTkLabel(row, text="点一下录制", font=f(10), text_color=DIM).pack(side="left", padx=(6, 0))
        self._form_clear_button(row, key, entry)
        self.form_widgets[key] = entry
        self.form_spec[key] = "hotkey"

    def _form_field_key_list(self, key: str, label: str, values):
        row = self._form_row(label)
        values = [v for v in (values or []) if str(v).strip()]
        shown = "，".join(_hk_compact(v) for v in values) if values else "未设置"
        entry = self._entry(row, shown, 140)
        entry._hk_readonly = True
        entry.configure(state="readonly")
        entry.pack(side="left")
        entry.bind("<Button-1>", lambda _e, k=key, w=entry: self._append_form_key(k, w))
        ctk.CTkLabel(row, text="点一下追加", font=f(10), text_color=DIM).pack(side="left", padx=(6, 0))
        self._form_clear_button(row, key, entry)
        self.form_widgets[key] = entry
        self.form_spec[key] = "keylist"

    def _form_clear_button(self, row, key: str, entry):
        def clear():
            self._set_entry(entry, "未设置")
            self._collect_form_into_step()
        ctk.CTkButton(row, text="清空", width=42, height=26, corner_radius=6, font=f(10),
                      fg_color="#101720", hover_color="#2b1620", text_color=MUTED,
                      border_width=1, border_color=LINE, command=clear).pack(side="left", padx=(4, 0))

    def _record_form_key(self, key: str, widget):
        def done(combo):
            self._set_entry(widget, _hk_compact(combo))
            self._collect_form_into_step()
            self._log(f"这一步的按键录成 {_hk_compact(combo)}")
        self._start_hotkey_record(key, on_done=done, title="这一步要按的键",
                                  current_text=widget.get(), allow_mouse=True)

    def _append_form_key(self, key: str, widget):
        def done(combo):
            text = widget.get()
            parts = [] if text in ("", "未设置") else [p.strip() for p in text.replace("，", ",").split(",") if p.strip()]
            parts.append(_hk_compact(combo))
            self._set_entry(widget, "，".join(parts))
            self._collect_form_into_step()
            self._log(f"按键序列追加 {_hk_compact(combo)}，当前 {len(parts)} 个")
        self._start_hotkey_record(key, on_done=done, title="追加一个键",
                                  current_text="", allow_mouse=True)

    def _form_template_picker(self, step: dict):
        folder = os.path.join(cfg_module.BASE_DIR, "templates")
        files = sorted(n for n in os.listdir(folder) if n.lower().endswith(".png")) \
            if os.path.isdir(folder) else []

        # ---- 大预览：模板到底长什么样，一眼看见 ----
        preview = ctk.CTkFrame(self.step_form, fg_color="#0a0f16", corner_radius=8,
                               border_width=1, border_color=LINE, height=150)
        preview.pack(fill="x", padx=6, pady=(2, 8))
        preview.pack_propagate(False)
        preview.grid_propagate(False)
        preview.grid_rowconfigure(0, weight=1)
        preview.grid_columnconfigure(0, weight=1)

        pic_label = ctk.CTkLabel(preview, text="", font=f(10), text_color=DIM, justify="center")
        pic_label.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 0))
        meta_label = ctk.CTkLabel(preview, text="", font=f(9), text_color=DIM, anchor="s")
        meta_label.grid(row=1, column=0, sticky="ew", padx=10, pady=(2, 6))

        def refresh_preview():
            tpl = self._form_templates[0] if self._form_templates else ""
            path = _abs_template(tpl)
            if not path:
                pic_label.configure(image=None, text="还没选模板图\n点下面的「采集」，框住要让脚本找的东西")
                meta_label.configure(text="")
                return
            status, hint = _thumb_status(path)
            if status == THUMB_OK:
                image = _thumb_image(path, 430, 104)
                pic_label.configure(image=image, text="")
                pic_label.image = image
                try:
                    with Image.open(path) as im:
                        size_text = f"{im.width}×{im.height}px"
                except Exception:
                    size_text = ""
                meta_label.configure(text=f"{os.path.basename(path)}　{size_text}")
            else:
                # 缺失 / 损坏：明确占位，不报错中断
                pic_label.configure(image=None, text=hint or "图片不存在")
                meta_label.configure(text=os.path.basename(path))

        # ---- 模板下拉：带缩略图 + 悬停大图，覆盖 templates 里全部 .png ----
        def pick(name: str):
            rel = os.path.join("templates", name).replace("\\", "/")
            self._form_templates = [rel]
            step["templates"] = list(self._form_templates)
            self._refresh_step_list()
            self._highlight_step(self.selected_step)
            refresh_preview()

        items = [{"label": "未选模板", "path": None}]
        for name in files:
            items.append({"label": name, "path": os.path.join(folder, name)})

        row = self._form_row("模板图")
        current = os.path.basename(self._form_templates[0]) if self._form_templates else None
        menu = ThumbOptionMenu(row, items, command=lambda v, _it: pick(v) if v != "未选模板" else None,
                               width=220, height=28, current=current,
                               placeholder="未选模板")
        menu.pack(side="left", fill="x", expand=True)
        self.template_menu = menu

        def capture():
            name = f"script_{self.selected_step + 1:02d}"
            selected = self.window_menu.get()
            hwnd = None if selected == AUTO_WINDOW else window.find_window(selected)
            path, score = capture_region(self, name, hint="框住要让脚本找的那个东西", hwnd=hwnd)
            if path:
                rel = os.path.join("templates", os.path.basename(path)).replace("\\", "/")
                self._form_templates = [rel]
                step["templates"] = list(self._form_templates)
                self._refresh_step_list()
                self._highlight_step(self.selected_step)
                menu.set(os.path.basename(rel))
                refresh_preview()
                self._log(f"模板已保存 {name}.png，自检分数 {score:.3f}")

        ctk.CTkButton(row, text="采集", width=52, height=26, corner_radius=6, font=f(11),
                      fg_color="#17222f", hover_color="#1e2c3d", text_color="#6fa4ff",
                      border_width=1, border_color="#2e4a6b", command=capture).pack(side="right")
        refresh_preview()

    # ---- 多分支：一行一个「找哪张图 → 跳到第几步」----
    def _form_branch_cases(self, step: dict):
        cases = [c for c in (step.get("cases") or []) if isinstance(c, dict)]
        if not cases:
            cases = [{"templates": [], "roi": None, "threshold": 0.88, "goto": 1}]
            step["cases"] = cases

        folder = os.path.join(cfg_module.BASE_DIR, "templates")
        names = (sorted(n for n in os.listdir(folder) if n.lower().endswith(".png"))
                 if os.path.isdir(folder) else [])

        # 带缩略图 + 悬停大图的下拉选项；「未选模板」是纯文字项
        items = [{"label": "未选模板", "path": None}]
        for name in names:
            items.append({"label": name, "path": os.path.join(folder, name)})

        self._form_row("分支")
        box = ctk.CTkFrame(self.step_form, fg_color="transparent")
        box.pack(fill="x", padx=6, pady=2)

        for index, case in enumerate(cases):
            row = ctk.CTkFrame(box, fg_color=CARD, corner_radius=7)
            row.pack(fill="x", pady=3)
            tpls = [t for t in (case.get("templates") or []) if t]
            current = os.path.basename(tpls[0]) if tpls else "未选模板"
            menu = ThumbOptionMenu(row, items, width=150, height=26,
                                   current=(current if current in names else "未选模板"),
                                   placeholder="未选模板")
            menu.pack(side="left", padx=(6, 4), pady=4)
            # 选中即写回模型（get() 返回 label，_collect_branch_cases 直接消费）
            menu.set_command(lambda _v, _it: self._collect_form_into_step(light=True))

            entry = self._entry(row, str(int(case.get("goto", 1) or 1)), 46)
            entry.pack(side="left")
            entry.bind("<KeyRelease>", lambda _e: self._collect_form_into_step(light=True))
            ctk.CTkLabel(row, text="步", font=f(10), text_color=DIM).pack(side="left", padx=(3, 4))

            ctk.CTkButton(row, text="✕", width=24, height=24, corner_radius=6, font=f(10),
                          fg_color="transparent", hover_color="#222c3a", text_color=DIM,
                          command=lambda i=index: self._drop_branch_case(i)
                          ).pack(side="right", padx=(0, 6))
            self.branch_rows.append({"menu": menu, "goto": entry})

        ctk.CTkButton(box, text="＋ 加一个分支", height=26, corner_radius=7, font=f(11),
                      fg_color="#101720", hover_color="#182231", text_color=MUTED,
                      border_width=1, border_color=LINE,
                      command=self._add_branch_case).pack(fill="x", pady=(4, 0))
        self._branch_model_dirty = False      # 行和模型已经对齐了

    def _add_branch_case(self):
        self._collect_form_into_step()
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            return
        step = steps[self.selected_step]
        step.setdefault("cases", []).append(
            {"templates": [], "roi": None, "threshold": 0.88, "goto": 1})
        self._branch_model_dirty = True
        # 延迟重建：正处在按钮自己的回调里，先销毁自己的控件容易出怪问题
        self.after(30, self._render_step_form)

    def _drop_branch_case(self, index: int):
        self._collect_form_into_step()
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            return
        cases = steps[self.selected_step].get("cases") or []
        if not (0 <= index < len(cases)):
            return
        if len(cases) <= 1:
            self._log("至少留一个分支；不想用就换个步骤类型")
            return
        cases.pop(index)
        self._branch_model_dirty = True
        self.after(30, self._render_step_form)

    def _form_roi_picker(self):
        row = self._form_row("识别区域")
        label = ctk.CTkLabel(row, text="", font=f(11), text_color=MUTED, anchor="w")
        label.pack(side="left", fill="x", expand=True)

        def refresh():
            if self._form_roi:
                x1, y1, x2, y2 = self._form_roi
                label.configure(text=f"[{x1}, {y1}] → [{x2}, {y2}]   {x2 - x1}×{y2 - y1}",
                                text_color=TEXT)
            else:
                label.configure(text="全屏（直接在画面上拖框更快）", text_color=MUTED)

        def pick():
            hwnd = None
            selected = self.window_menu.get()
            if selected and selected != AUTO_WINDOW:
                hwnd = window.find_window(selected)
            roi = select_client_region(self, hwnd, hint="框住要找图的区域（客户区坐标）")
            if roi:
                self._form_roi = roi
                step = self.script["steps"][self.selected_step]
                step["roi"] = list(roi)
                refresh()
                self._refresh_step_list()
                self._highlight_step(self.selected_step)

        def clear():
            self._form_roi = None
            step = self.script["steps"][self.selected_step]
            step["roi"] = None
            refresh()
            self._refresh_step_list()
            self._highlight_step(self.selected_step)

        ctk.CTkButton(row, text="清除", width=48, height=26, corner_radius=6, font=f(11),
                      fg_color="transparent", hover_color="#222c3a", text_color=DIM,
                      command=clear).pack(side="right", padx=(4, 0))
        ctk.CTkButton(row, text="全屏框选", width=72, height=26, corner_radius=6, font=f(11),
                      fg_color="#101720", hover_color="#182231", text_color=MUTED,
                      border_width=1, border_color=LINE, command=pick).pack(side="right")
        refresh()

    def _collect_form_into_step(self, light: bool = False):
        """把右侧表单写回当前步骤；light=True 时只更新摘要，不重建列表（避免输入框失焦）。"""
        steps = self.script.get("steps", [])
        if not (0 <= self.selected_step < len(steps)):
            return
        step = steps[self.selected_step]
        for key, widget in self.form_widgets.items():
            spec = self.form_spec.get(key, "text")
            raw = widget.get()
            if key in self.form_maps:
                raw = self.form_maps[key].get(raw, raw)
            if isinstance(spec, tuple) and spec[0] == "number":
                _, low, high = spec
                try:
                    value = float(str(raw).strip()) if "." in str(raw) else int(float(str(raw)))
                except ValueError:
                    continue
                if low is not None:
                    value = max(low, value)
                if high is not None:
                    value = min(high, value)
                step[key] = value
            elif spec == "hotkey":
                step[key] = _hk_from_display(str(raw)) or "e"
            elif spec == "keylist":
                parts = [p.strip() for p in str(raw).replace("，", ",").split(",") if p.strip()]
                parsed = [_hk_from_display(p) for p in parts]
                step[key] = [p for p in parsed if p] or ["e"]
            elif spec == "text":
                text = str(raw)
                if key in ("colors", "scales", "keys"):
                    parts = [p.strip() for p in text.replace("，", ",").split(",") if p.strip()]
                    if key == "scales":
                        parsed = []
                        for p in parts:
                            try:
                                parsed.append(float(p))
                            except ValueError:
                                pass
                        step[key] = parsed or [1.0]
                    elif key == "keys":
                        step[key] = [p.lower() for p in parts]
                    else:
                        step[key] = parts
                else:
                    step[key] = text
            else:
                step[key] = raw
        step["roi"] = (list(self._form_roi) if step.get("type") in ("find_pic", "find_color") and self._form_roi
                       else None)
        if step.get("type") == "find_pic":
            step["templates"] = list(self._form_templates)
        if step.get("type") == "branch":
            step["cases"] = self._collect_branch_cases(step)

        if light:
            for item in getattr(self, "step_rows", []):
                if item["index"] == self.selected_step:
                    item["summary"].configure(text=script_module.step_summary(step))
                    break
        self._refresh_jump_hint()

    def _collect_branch_cases(self, step: dict) -> list:
        """把分支行上的「模板下拉 + 步号输入」写回 cases。

        原有 case 里的 roi / threshold 界面没露出来（需要手改 json），
        这里按序号保留，别因为点了一下界面就被抹掉。
        """
        rows = getattr(self, "branch_rows", []) or []
        if not rows:
            return [c for c in (step.get("cases") or []) if isinstance(c, dict)]
        old = [c for c in (step.get("cases") or []) if isinstance(c, dict)]
        if getattr(self, "_branch_model_dirty", False) and len(rows) != len(old):
            # 刚加/刚删过分支，但行还没重建（重建是延迟的）。
            # 这时候按旧行数回写会把刚加的那条冲掉、或者把刚删的又写回来，直接用模型。
            return list(old)
        cases = []
        for index, row in enumerate(rows):
            base = dict(old[index]) if index < len(old) else {"roi": None, "threshold": 0.88}
            name = row["menu"].get()
            base["templates"] = [] if name == "未选模板" else [f"templates/{name}"]
            try:
                goto = int(float(str(row["goto"].get()).strip() or 1))
            except ValueError:
                goto = int(base.get("goto", 1) or 1)
            base["goto"] = max(1, goto)
            cases.append(base)
        return cases

    # ------------------------------------------------------------------
    # 脚本：运行控制
    # ------------------------------------------------------------------
    def _script_toggle(self, source: str = ""):
        """图色脚本快捷启停：按一下开跑，再按一下停。热键和界面按钮都走这里。"""
        if self.runner and self.runner.is_alive():
            self._script_stop()
            self._log("热键停止图色脚本" if source == "hotkey" else "停止图色脚本")
            return
        if not self.script.get("steps"):
            self._log("当前脚本没有步骤，先选一个脚本")
            return
        self._script_start(False)

    def _script_start(self, single: bool = False):
        if self.runner and self.runner.is_alive():
            self._log("脚本正在运行，先停止")
            return
        self._collect_form_into_step()
        steps = self.script.get("steps", [])
        if not steps:
            self._log("脚本是空的，先加步骤")
            return
        if single and not (0 <= self.selected_step < len(steps)):
            self._log("先选中要单步执行的步骤")
            return

        hwnd = None
        selected = self.window_menu.get()
        if selected and selected != AUTO_WINDOW:
            hwnd = window.find_window(selected)
            if not hwnd:
                self._log("选中的窗口没找到，脚本将拒绝运行（不会退化成对屏幕乱点）")
        elif not single:
            self._log("没选窗口，脚本将拒绝运行；请先在顶栏选择游戏窗口")

        script = copy.deepcopy(self.script)
        # 注意：后台线程里绝对不能直接碰 Tk 控件（after() 也会卡住线程），
        # 一律通过队列把事件丢回主线程处理。
        self.runner = script_module.ScriptRunner(
            script, hwnd,
            settings=self.cfg.get("settings", {}),
            log=logging.getLogger("script"),
            on_step=lambda i: self.ui_events.put(("step", i)),
            on_result=lambda i, r: self.ui_events.put(("result", i, r)),
            on_done=lambda: self.ui_events.put(("done",)),
            single_index=(self.selected_step if single else None),
        )
        self.runner.start()
        self.script_run_btn.configure(text="运行中…", fg_color="#2a5a4f", text_color="#c9f5ea")
        self.script_status.configure(text=("单步执行中" if single else "脚本运行中"), text_color=ACCENT)
        self._log("▶ 单步执行" if single else "▶ 脚本开始运行")

    def _script_stop(self):
        if self.runner and self.runner.is_alive():
            self.runner.stop()
            self._log("脚本收到停止请求")
        else:
            self._log("当前没有在运行的脚本")

    def _script_done(self):
        self.script_run_btn.configure(text="▶  运行", fg_color=ACCENT, text_color="#04201a")
        self.script_status.configure(text="已停止", text_color=DIM)
        self._log("脚本已结束")

    def _show_step_result(self, index: int, result):
        for item in getattr(self, "step_rows", []):
            if item["index"] == index:
                if result.ok:
                    detail = f"✓ {result.score:.3f}" if result.score else "✓"
                    item["result"].configure(text=f"{detail} {result.ms:.0f}ms", text_color=ACCENT)
                else:
                    item["result"].configure(text=f"✗ {result.ms:.0f}ms", text_color=WARN)
                break

    # ==================================================================
    # 页面 5：设置
    # ==================================================================
    def _build_page_settings(self):
        page = self.pages["settings"]
        holder = ctk.CTkFrame(page, fg_color="transparent")
        holder.pack(fill="both", expand=True, pady=(10, 0))

        # 底部按钮先占位，滚动区再填满剩下的空间（否则会被挤到下面看不见）
        bar = ctk.CTkFrame(holder, fg_color="transparent")
        bar.pack(side="bottom", fill="x", pady=(8, 4))
        ctk.CTkButton(bar, text="保存设置", width=120, height=38, corner_radius=9, font=f(13, "bold"),
                      fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#04201a",
                      command=self._save_config).pack(side="left")
        ctk.CTkButton(bar, text="恢复默认", width=100, height=38, corner_radius=9, font=f(12),
                      fg_color="#101720", hover_color="#182231", text_color=MUTED,
                      border_width=1, border_color=LINE,
                      command=self._reset_defaults).pack(side="left", padx=(10, 0))
        ctk.CTkLabel(bar, text="改完点保存，写入 config.json", font=f(11),
                     text_color=DIM).pack(side="left", padx=12)

        scroll = ctk.CTkScrollableFrame(holder, fg_color="transparent")
        scroll.pack(fill="both", expand=True)

        # 两列排布，避免一行拉满 1600px 显得空
        grid = ctk.CTkFrame(scroll, fg_color="transparent")
        grid.pack(fill="both", expand=True)
        grid.grid_columnconfigure(0, weight=1, uniform="col")
        grid.grid_columnconfigure(1, weight=1, uniform="col")
        left_col = ctk.CTkFrame(grid, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="new", padx=(0, 6))
        right_col = ctk.CTkFrame(grid, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="new", padx=(6, 0))

        # ---- 输入 ----
        card = self._card(left_col)
        card.pack(fill="x", pady=(0, 10))
        self._card_header(card, "输入", "所有点击和按键的默认手感")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=(8, 12))

        row = self._field_row(body, "按压时长", "按住多久，毫秒")
        self.set_entries["press_ms"] = self._entry(row, "60")
        self.set_entries["press_ms"].pack(side="left")

        row = self._field_row(body, "随机间隔", "毫秒，每次动作后额外随机等待")
        self.set_entries["jitter_ms"] = self._entry(row, "0")
        self.set_entries["jitter_ms"].pack(side="left")

        row = self._field_row(body, "坐标抖动 X / Y", "像素")
        self.set_entries["jitter_x"] = self._entry(row, "6", 70)
        self.set_entries["jitter_x"].pack(side="left")
        self.set_entries["jitter_y"] = self._entry(row, "6", 70)
        self.set_entries["jitter_y"].pack(side="left", padx=(8, 0))

        row = self._field_row(body, "瞬间定位", "关掉会走曲线，全屏易点偏")
        self.set_switches["instant_move"] = ctk.CTkSwitch(
            row, text="", width=42, switch_width=38, switch_height=19, progress_color=ACCENT,
            fg_color="#2b394d", button_color="#e9f6f3")
        self.set_switches["instant_move"].pack(side="left")

        # ---- 快捷键（放右列第一块，打开设置页就能看到）----
        card = self._card(right_col)
        card.pack(fill="x", pady=(0, 10))
        self._card_header(card, "快捷键", "点输入框直接录制，按下想要的键；Esc 取消")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=(8, 12))

        hotkey_labels = [
            ("clicker_toggle", "连点启停"),
            ("macro_record", "宏录制"),
            ("macro_play", "宏回放"),
            ("pause_resume", "智能挂机 暂停/继续"),
            ("emergency_stop", "一键急停（停止所有功能）"),
        ]
        for index, (key, label) in enumerate(hotkey_labels):
            row = ctk.CTkFrame(body, fg_color="transparent")
            row.pack(fill="x", pady=3)
            ctk.CTkLabel(row, text=label, font=f(12), text_color="#c6d3e6",
                         width=170, anchor="w").pack(side="left")
            entry = self._entry(row, "F9", 130)
            entry.configure(state="readonly")
            entry._hk_readonly = True      # _set_entry 写完要还原成只读
            entry.pack(side="left")
            entry.bind("<Button-1>", lambda _e, k=key: self._start_hotkey_record(k))
            ctk.CTkLabel(row, text="点一下录制", font=f(9), text_color=DIM).pack(side="left", padx=(8, 0))
            self.hotkey_entries[key] = entry

        # ---- 录制 ----
        card = self._card(left_col)
        card.pack(fill="x", pady=(0, 10))
        self._card_header(card, "录制", "勾选要记录的事件；鼠标移动默认关，否则一秒几千条")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=(8, 12))

        flags_row = ctk.CTkFrame(body, fg_color="transparent")
        flags_row.pack(fill="x", pady=4)
        for key, label in (("keyboard", "键盘按键"), ("mouse_click", "鼠标点击"),
                           ("wheel", "滚轮"), ("mouse_move", "鼠标移动")):
            switch = ctk.CTkSwitch(flags_row, text=label, font=f(12), text_color="#c6d3e6",
                                   progress_color=ACCENT, fg_color="#2b394d",
                                   button_color="#e9f6f3", switch_width=38, switch_height=19)
            switch.pack(side="left", padx=(0, 22))
            self.set_switches[f"rec_{key}"] = switch

        row = self._field_row(body, "步数上限", "超过就自动停止录制")
        self.set_entries["max_steps"] = self._entry(row, "5000", 110)
        self.set_entries["max_steps"].pack(side="left")

        row = self._field_row(body, "宏目录", macro_module.macro_dir())
        ctk.CTkButton(row, text="打开", width=56, height=26, corner_radius=6, font=f(11),
                      fg_color="#101720", hover_color="#182231", text_color=MUTED,
                      border_width=1, border_color=LINE,
                      command=lambda: os.startfile(macro_module.macro_dir())).pack(side="left")

        # ---- 运行 ----
        card = self._card(right_col)
        card.pack(fill="x", pady=(0, 10))
        self._card_header(card, "运行", "宏回放的重复与速度")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=(8, 12))

        row = self._field_row(body, "重复次数", "0 = 一直重复到手动停")
        self.set_entries["repeat"] = self._entry(row, "0", 110)
        self.set_entries["repeat"].pack(side="left")

        row = self._field_row(body, "每轮等待", "毫秒，一轮结束后歇多久")
        self.set_entries["round_wait_ms"] = self._entry(row, "0", 110)
        self.set_entries["round_wait_ms"].pack(side="left")

        row = self._field_row(body, "速度倍率", "只缩放间隔，不动按压")
        self.set_entries["speed"] = self._entry(row, "1.0", 110)
        self.set_entries["speed"].pack(side="left")

        # ---- 性能 / 界面 ----
        card = self._card(left_col)
        card.pack(fill="x", pady=(0, 10))
        self._card_header(card, "性能 / 界面", "界面卡顿在这里调")
        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=16, pady=(8, 12))

        row = self._field_row(body, "状态刷新间隔", "毫秒，越大越省 CPU、界面越顺滑")
        self.set_entries["poll_interval_ms"] = self._entry(row, "200", 110)
        self.set_entries["poll_interval_ms"].pack(side="left")

        row = self._field_row(body, "点 × 的行为", "最小化 = 收到任务栏，后台继续运行")
        self.close_action_menu = ctk.CTkOptionMenu(
            row, values=["真正退出", "最小化到任务栏"], width=170, height=30,
            corner_radius=7, font=f(12), fg_color="#0f151d", button_color="#1b2330",
            button_hover_color="#26303f", text_color=TEXT, dropdown_font=f(12))
        self.close_action_menu.pack(side="left")

    # ==================================================================
    # 技能行
    # ==================================================================
    def _config_columns(self, frame):
        widths = [(62, 0), (0, 1), (80, 0), (64, 0), (78, 0), (54, 0), (34, 0)]
        for index, (width, weight) in enumerate(widths):
            if weight:
                frame.grid_columnconfigure(index, weight=1)
            elif width:
                frame.grid_columnconfigure(index, minsize=width, weight=0)

    def _add_slider(self, parent, key: str, label: str, display: str, low: float, high: float):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=(2, 9))

        head = ctk.CTkFrame(row, fg_color="transparent")
        head.pack(fill="x")
        ctk.CTkLabel(head, text=label, font=f(12), text_color="#c6d3e6").pack(side="left")
        value_label = ctk.CTkLabel(head, text=display, font=f(11, "bold"), text_color=ACCENT,
                                   fg_color="#132a26", corner_radius=6, width=58, height=20)
        value_label.pack(side="right")

        slider = ctk.CTkSlider(row, from_=low, to=high, height=10, corner_radius=5,
                               fg_color="#101720", progress_color=ACCENT,
                               button_color="#e9f6f3", button_hover_color="#ffffff",
                               command=lambda v: self._on_slider(key, v))
        slider.pack(fill="x", pady=(4, 0))
        self.slider_widgets[key] = (slider, value_label)

    def _on_slider(self, key: str, value: float):
        _, label = self.slider_widgets[key]
        if key == "threshold":
            label.configure(text=f"{value:.2f}")
        elif key in ("check_interval", "click_cooldown"):
            label.configure(text=f"{value:.2f} s")
        elif key == "click_jitter":
            label.configure(text=f"{int(round(value))} px")
        elif key == "cooldown_jitter":
            label.configure(text=f"{int(round(value * 100))} %")

    def _add_switch(self, parent, key: str, label: str):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=3)
        ctk.CTkLabel(row, text=label, font=f(12), text_color="#c6d3e6").pack(side="left")
        switch = ctk.CTkSwitch(row, text="", width=42, height=20, switch_width=38, switch_height=19,
                               progress_color=ACCENT, fg_color="#2b394d",
                               button_color="#e9f6f3", button_hover_color="#ffffff")
        switch.pack(side="right")
        self.switch_widgets[key] = switch

    def _on_add_skill(self):
        self._add_skill_row({"name": "新技能", "key": "", "cooldown": 8.0,
                             "priority": len(self.skill_rows) + 1, "hold_ms": 60, "enabled": True})
        self._log("已新增一行技能，填好键位后记得保存")

    def _add_skill_row(self, skill: dict):
        row = ctk.CTkFrame(self.skill_list, fg_color=CARD, corner_radius=9,
                           height=46, border_width=1, border_color="#1c2634")
        row.pack(fill="x", pady=3, padx=2)
        self._config_columns(row)

        entry_kw = dict(height=30, corner_radius=7, border_width=1, fg_color="#0f151d",
                        border_color=LINE, text_color=TEXT, font=f(12))

        key_entry = ctk.CTkEntry(row, width=66, height=30, justify="center", corner_radius=7,
                                 border_width=1, fg_color="#0f151d", border_color=LINE,
                                 text_color=ACCENT,
                                 font=ctk.CTkFont(family=FONT, size=13, weight="bold"))
        skill_key = str(skill.get("key", "")).strip()
        key_entry.insert(0, _hk_key_text(skill_key) if skill_key else "点此录制")
        key_entry._hk_readonly = True
        key_entry.configure(state="readonly")
        key_entry.grid(row=0, column=0, padx=(4, 4), pady=8, sticky="ew")
        key_entry.bind("<Button-1>", lambda _e, w=key_entry: self._record_skill_key(w))

        name_entry = ctk.CTkEntry(row, justify="left", **entry_kw)
        name_entry.insert(0, str(skill.get("name", "")))
        name_entry.grid(row=0, column=1, padx=4, pady=8, sticky="ew")

        cd_entry = ctk.CTkEntry(row, width=62, justify="center", **entry_kw)
        cd_entry.insert(0, f"{float(skill.get('cooldown', 8.0)):.1f}")
        cd_entry.grid(row=0, column=2, padx=4, pady=8, sticky="ew")

        prio_entry = ctk.CTkEntry(row, width=44, justify="center", **entry_kw)
        prio_entry.insert(0, str(int(skill.get("priority", 1))))
        prio_entry.grid(row=0, column=3, padx=4, pady=8, sticky="ew")

        hold_entry = ctk.CTkEntry(row, width=58, justify="center", **entry_kw)
        hold_entry.insert(0, str(int(skill.get("hold_ms", 60))))
        hold_entry.grid(row=0, column=4, padx=4, pady=8, sticky="ew")

        switch = ctk.CTkSwitch(row, text="", width=42, height=20, switch_width=38, switch_height=19,
                               progress_color=ACCENT, fg_color="#2b394d",
                               button_color="#e9f6f3", button_hover_color="#ffffff")
        if skill.get("enabled", True):
            switch.select()
        else:
            switch.deselect()
        switch.grid(row=0, column=5, padx=4)
        switch.configure(command=self._update_skill_count)

        item = {"frame": row, "key": key_entry, "name": name_entry, "cooldown": cd_entry,
                "priority": prio_entry, "hold": hold_entry, "enabled": switch}
        self.skill_rows.append(item)

        delete_btn = ctk.CTkButton(row, text="✕", width=24, height=24, corner_radius=6, font=f(11),
                                   fg_color="transparent", hover_color="#2b1620", text_color=DIM,
                                   command=lambda: self._remove_skill_row(item))
        delete_btn.grid(row=0, column=6, padx=(0, 4))

        # 悬停高亮：整行变色，鼠标在任意输入框上也算
        def on_enter(_event=None):
            row.configure(fg_color="#1d2735", border_color="#2f4059")

        def on_leave(_event=None):
            row.configure(fg_color=CARD, border_color="#1c2634")

        for widget in (row, key_entry, name_entry, cd_entry, prio_entry, hold_entry, delete_btn):
            widget.bind("<Enter>", on_enter, add="+")
            widget.bind("<Leave>", on_leave, add="+")

        self._update_skill_count()

    def _set_all_skills(self, enabled: bool):
        for item in self.skill_rows:
            if enabled:
                item["enabled"].select()
            else:
                item["enabled"].deselect()
        self._update_skill_count()

    def _update_skill_count(self):
        total = len(self.skill_rows)
        enabled = sum(1 for item in self.skill_rows if item["enabled"].get())
        if hasattr(self, "skill_count"):
            self.skill_count.configure(text=f"{total} 条 · 启用 {enabled} 条")

    def _remove_skill_row(self, item):
        item["frame"].destroy()
        if item in self.skill_rows:
            self.skill_rows.remove(item)
        self._update_skill_count()

    def _clear_skill_rows(self):
        for item in list(self.skill_rows):
            item["frame"].destroy()
        self.skill_rows.clear()
        self._update_skill_count()

    # ==================================================================
    # 配置读写
    # ==================================================================
    def _load_cfg_to_ui(self):
        cfg = self.cfg
        self._clear_skill_rows()
        for skill in cfg.get("skills", []):
            self._add_skill_row(skill)

        self.slider_widgets["threshold"][0].set(float(cfg["entry"].get("threshold", 0.85)))
        self.slider_widgets["check_interval"][0].set(float(cfg["entry"].get("check_interval", 0.4)))
        self.slider_widgets["click_jitter"][0].set(float(cfg["entry"].get("click_jitter_px", 6)))
        self.slider_widgets["cooldown_jitter"][0].set(float(cfg["timing"].get("cooldown_jitter", 0.15)))
        self.slider_widgets["click_cooldown"][0].set(float(cfg["entry"].get("click_cooldown", 3.0)))
        for key in ("threshold", "check_interval", "click_jitter", "cooldown_jitter", "click_cooldown"):
            self._on_slider(key, self.slider_widgets[key][0].get())

        if cfg["window"].get("auto_activate", True):
            self.switch_widgets["auto_activate"].select()
        else:
            self.switch_widgets["auto_activate"].deselect()
        if cfg["safety"].get("corner_failsafe", True):
            self.switch_widgets["corner_failsafe"].select()
        else:
            self.switch_widgets["corner_failsafe"].deselect()

        keyword = cfg["window"].get("title_keyword", "")
        if keyword:
            self.window_menu.set(keyword)
            self._update_mode_label(keyword)
        else:
            self.window_menu.set(AUTO_WINDOW)
            self.mode_label.configure(text="模式：自动取前台窗口")

        for key in TEMPLATE_LABELS:
            self._refresh_template_tile(key)

        # 连点
        ck = cfg.get("clicker", {})
        self.ck_button.set({"left": "左键", "right": "右键", "middle": "中键"}.get(ck.get("button", "left"), "左键"))
        self.ck_mode.set({"click": "连点", "hold_click": "连摁", "press_hold": "长按"}.get(ck.get("mode", "click"), "连点"))
        self._set_entry(self.ck_interval, ck.get("interval_ms", 50))
        self._set_entry(self.ck_press, ck.get("press_ms", 5))
        self._set_entry(self.ck_hold, ck.get("hold_ms", 300))
        self._set_entry(self.ck_repeat, ck.get("repeat", 0))
        self._set_entry(self.ck_max, ck.get("max_seconds", 0))
        self._set_entry(self.ck_delay, ck.get("start_delay_ms", 0))
        self._on_clicker_mode(self.ck_mode.get())   # 按当前模式把用不上的输入框灰掉
        if ck.get("require_foreground", True):
            self.ck_require.select()
        else:
            self.ck_require.deselect()

        self._ck_combo = str(cfg.get("hotkeys", {}).get("clicker_toggle", "f9")).lower()
        self._sync_ck_hotkey_widget()
        self._on_interval_typed()
        self._refresh_ck_banner()

        # 设置页
        settings = cfg.get("settings", {})
        for key in ("press_ms", "jitter_ms", "jitter_x", "jitter_y", "max_steps",
                    "repeat", "round_wait_ms", "speed"):
            if key in self.set_entries:
                self._set_entry(self.set_entries[key], settings.get(key, ""))
        if settings.get("instant_move", True):
            self.set_switches["instant_move"].select()
        else:
            self.set_switches["instant_move"].deselect()
        flags = settings.get("record_flags", {})
        for key in ("keyboard", "mouse_click", "wheel", "mouse_move"):
            switch = self.set_switches.get(f"rec_{key}")
            if not switch:
                continue
            if flags.get(key, key != "mouse_move"):
                switch.select()
            else:
                switch.deselect()

        for key, entry in self.hotkey_entries.items():
            self._set_entry(entry, _hk_compact(cfg.get("hotkeys", {}).get(key, "")))
        self._sync_chip_text()

        # 性能 / 界面：状态刷新间隔 + 点 × 行为
        poll = int(settings.get("poll_interval_ms", 200))
        if "poll_interval_ms" in self.set_entries:
            self._set_entry(self.set_entries["poll_interval_ms"], poll)
        self._poll_interval_ms = max(50, min(2000, poll))
        close_action = settings.get("close_action", "exit")
        self.close_action_menu.set("最小化到任务栏" if close_action == "minimize" else "真正退出")

    def _record_skill_key(self, widget):
        """技能键只能绑一个键：录到组合键时只取主键，不让人以为 Ctrl+Z 能用。"""
        def done(combo):
            main = combo.split("+")[-1]
            self._set_entry(widget, _hk_key_text(main))
            if "+" in combo:
                self._log(f"技能键只支持单键，已取 {_hk_key_text(main)}")
        self._start_hotkey_record("skill_key", on_done=done, title="技能键",
                                  current_text=widget.get(), allow_mouse=False)

    def _collect_skills(self) -> list[dict]:
        skills = []
        for item in self.skill_rows:
            key = item["key"].get().strip().lower()
            if not key or key in ("点此录制", "未设置"):
                continue
            try:
                cooldown = max(0.2, float(item["cooldown"].get().strip() or "8"))
            except ValueError:
                cooldown = 8.0
            try:
                priority = int(float(item["priority"].get().strip() or "1"))
            except ValueError:
                priority = 1
            try:
                hold = max(0, int(float(item["hold"].get().strip() or "60")))
            except ValueError:
                hold = 60
            skills.append({
                "name": item["name"].get().strip() or key,
                "key": key,
                "cooldown": cooldown,
                "priority": priority,
                "hold_ms": hold,
                "enabled": bool(item["enabled"].get()),
            })
        return skills

    def _num(self, entry: ctk.CTkEntry, default: float, cast=float, low=None, high=None):
        try:
            value = cast(float(entry.get().strip() or default))
        except ValueError:
            value = cast(default)
        if low is not None:
            value = max(low, value)
        if high is not None:
            value = min(high, value)
        return value

    def _collect_cfg(self) -> dict:
        cfg = copy.deepcopy(self.cfg)
        selected = self.window_menu.get()
        cfg["window"]["title_keyword"] = "" if selected == AUTO_WINDOW else selected

        cfg["entry"]["threshold"] = round(float(self.slider_widgets["threshold"][0].get()), 2)
        cfg["entry"]["check_interval"] = round(float(self.slider_widgets["check_interval"][0].get()), 2)
        cfg["entry"]["click_jitter_px"] = int(round(float(self.slider_widgets["click_jitter"][0].get())))
        cfg["entry"]["click_cooldown"] = round(float(self.slider_widgets["click_cooldown"][0].get()), 1)
        cfg["timing"]["cooldown_jitter"] = round(float(self.slider_widgets["cooldown_jitter"][0].get()), 3)

        cfg["window"]["auto_activate"] = bool(self.switch_widgets["auto_activate"].get())
        cfg["safety"]["corner_failsafe"] = bool(self.switch_widgets["corner_failsafe"].get())

        skills = self._collect_skills()
        if skills:
            cfg["skills"] = skills

        # 连点：只点，不移鼠标
        cfg["clicker"] = {
            "button": {"左键": "left", "右键": "right", "中键": "middle"}.get(self.ck_button.get(), "left"),
            "mode": {"连点": "click", "连摁": "hold_click", "长按": "press_hold"}.get(self.ck_mode.get(), "click"),
            "interval_ms": self._num(self.ck_interval, 50, int, 5, 60000),
            "press_ms": self._num(self.ck_press, 5, int, 1, 200),
            "hold_ms": self._num(self.ck_hold, 300, int, 0, 60000),
            "repeat": self._num(self.ck_repeat, 0, int, 0),
            "max_seconds": self._num(self.ck_max, 0, int, 0, 86400),
            "start_delay_ms": self._num(self.ck_delay, 0, int, 0, 30000),
            "require_foreground": bool(self.ck_require.get()),
        }

        # 设置
        cfg["settings"]["press_ms"] = self._num(self.set_entries["press_ms"], 60, int, 1, 2000)
        cfg["settings"]["jitter_ms"] = self._num(self.set_entries["jitter_ms"], 0, int, 0, 5000)
        cfg["settings"]["jitter_x"] = self._num(self.set_entries["jitter_x"], 6, int, 0, 50)
        cfg["settings"]["jitter_y"] = self._num(self.set_entries["jitter_y"], 6, int, 0, 50)
        cfg["settings"]["max_steps"] = self._num(self.set_entries["max_steps"], 5000, int, 100, 100000)
        cfg["settings"]["repeat"] = self._num(self.set_entries["repeat"], 0, int, 0)
        cfg["settings"]["round_wait_ms"] = self._num(self.set_entries["round_wait_ms"], 0, int, 0, 600000)
        cfg["settings"]["speed"] = round(self._num(self.set_entries["speed"], 1.0, float, 0.06, 15.0), 2)
        cfg["settings"]["instant_move"] = bool(self.set_switches["instant_move"].get())
        cfg["settings"]["poll_interval_ms"] = self._num(self.set_entries["poll_interval_ms"], 200, int, 50, 2000)
        cfg["settings"]["close_action"] = "minimize" if self.close_action_menu.get() == "最小化到任务栏" else "exit"
        cfg["settings"]["record_flags"] = {
            "keyboard": bool(self.set_switches["rec_keyboard"].get()),
            "mouse_click": bool(self.set_switches["rec_mouse_click"].get()),
            "wheel": bool(self.set_switches["rec_wheel"].get()),
            "mouse_move": bool(self.set_switches["rec_mouse_move"].get()),
        }

        hotkeys = {}
        for key, entry in self.hotkey_entries.items():
            value = _hk_normalize(entry.get())
            if value:
                hotkeys[key] = value
        if hotkeys:
            cfg["hotkeys"].update(hotkeys)
        return cfg

    def _save_config(self):
        self.cfg = self._collect_cfg()
        cfg_module.save(self.cfg, self.config_path)
        self._sync_chip_text()
        self._register_hotkeys()
        self._log("配置已保存到 config.json（热键已重新注册）")

    def _reset_defaults(self):
        self.cfg = copy.deepcopy(cfg_module.DEFAULT_CONFIG)
        cfg_module.save(self.cfg, self.config_path)
        self._load_cfg_to_ui()
        self._register_hotkeys()
        self._log("已恢复默认配置")

    # ==================================================================
    # 窗口选择
    # ==================================================================
    def _refresh_windows(self, silent: bool = False):
        titles = [item["title"] for item in window.list_windows()]
        self.window_titles = titles
        current = self.window_menu.get()
        values = [AUTO_WINDOW] + titles
        if current and current != AUTO_WINDOW and current not in values:
            values.append(current)
        self.window_menu.configure(values=values)
        self.window_menu.set(current if current in values else AUTO_WINDOW)
        if current and current != AUTO_WINDOW:
            self._update_mode_label(current)
        if not silent:
            self._log(f"已刷新窗口列表，共 {len(titles)} 个")

    def _on_window_select(self, value: str):
        if value == AUTO_WINDOW:
            self.mode_label.configure(text="模式：自动取前台窗口")
            canvas = getattr(self, "script_canvas", None)
            if canvas is not None:
                canvas.shot = None
                canvas._blank("「自动」模式没有固定窗口：先在上面选一个具体窗口")
            return
        self._update_mode_label(value)
        # 换窗口了，画面跟着换
        canvas = getattr(self, "script_canvas", None)
        if canvas is not None:
            canvas.after(80, lambda: canvas.refresh(quiet=True))

    def _update_mode_label(self, title: str):
        hwnd = window.find_window(title)
        if not hwnd:
            self.mode_label.configure(text="模式：窗口未找到", text_color=WARN)
            return
        mode = window.detect_mode(hwnd)
        width, height = window.get_client_size(hwnd)
        text = f"模式：{window.MODE_TEXT.get(mode, mode)} · {width}×{height}"
        self.mode_label.configure(text=text, text_color=DIM)

    # ==================================================================
    # 模板
    # ==================================================================
    def _refresh_template_tile(self, key: str):
        path = os.path.join(cfg_module.BASE_DIR, "templates", f"{key}.png")
        widgets = self.template_labels.get(key)
        if not widgets:
            return
        if not os.path.exists(path):
            widgets["thumb"].configure(image=None, text="未采集")
            widgets["score"].configure(text="尚未采集", text_color=DIM)
            return
        try:
            image = Image.open(path)
            image.thumbnail((100, 54))
            ctk_image = ctk.CTkImage(light_image=image, dark_image=image,
                                     size=(image.width, image.height))
            widgets["thumb"].configure(image=ctk_image, text="")
            widgets["thumb"].image = ctk_image
            widgets["score"].configure(text="已采集，可重新采集校验", text_color=DIM)
        except Exception as exc:
            widgets["score"].configure(text=f"读取失败：{exc}", text_color=WARN)

    def _capture_template(self, key: str):
        label = TEMPLATE_LABELS.get(key, key)
        self._log(f"准备采集「{label}」按钮，请在截图上框选……")
        selected = self.window_menu.get()
        hwnd = None if selected == AUTO_WINDOW else window.find_window(selected)
        path, score = capture_region(self, key, hint=f"框住「{label}」按钮（连同文字和边框）", hwnd=hwnd)
        if path:
            self._log(f"模板已保存：{key}.png   自检分数 {score:.3f}")
            widgets = self.template_labels.get(key)
            if widgets:
                color = ACCENT if score >= 0.90 else (WARN if score >= 0.85 else DANGER)
                widgets["score"].configure(text=f"自检分数 {score:.3f}", text_color=color)
            self._refresh_template_tile(key)
        else:
            self._log("已取消采集")

    # ==================================================================
    # 智能挂机：运行控制
    # ==================================================================
    def _toggle_run(self):
        if self.engine_thread and self.engine_thread.is_alive():
            self._stop()
        else:
            self._start()

    def _start(self):
        cfg = self._collect_cfg()
        if not cfg["skills"]:
            self._log("技能表是空的，先填一行键位再开始")
            return
        cfg_module.save(cfg, self.config_path)
        self.cfg = cfg

        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.engine = GameAutoEngine(cfg, dry_run=False)
        self.engine_thread = threading.Thread(target=self._engine_worker, daemon=True)
        self.engine_thread.start()
        self._set_running_ui(True)
        self._log("已开始运行：识别入口按钮 → 点击 → 循环放技能")

    def _engine_worker(self):
        try:
            self.engine.run(self.stop_event, self.pause_event)
        except Exception as exc:
            logging.getLogger("app").exception("引擎异常退出：%s", exc)

    def _stop(self):
        self.pause_event.clear()
        self.stop_event.set()
        self._log("正在停止……")
        self.after(400, lambda: self._set_running_ui(False))

    def _toggle_pause(self):
        if not (self.engine_thread and self.engine_thread.is_alive()):
            return
        if self.pause_event.is_set():
            self.pause_event.clear()
            self._log("已继续运行")
        else:
            self.pause_event.set()
            self._log("已暂停（F7 继续，F12 全停）")

    def _set_running_ui(self, running: bool):
        if running:
            self.main_button.configure(text="■  停止", fg_color=DANGER, hover_color=DANGER_HOVER,
                                       text_color="#ffffff")
            self.status_label.configure(text="运行中 00:00", text_color=ACCENT)
            self.status_dot.configure(text_color=ACCENT)
        else:
            self.main_button.configure(text="▶  开始", fg_color=ACCENT, hover_color=ACCENT_HOVER,
                                       text_color="#04201a")
            self.status_label.configure(text="待机中 · 已就绪", text_color=MUTED)
            self.status_dot.configure(text_color="#8a97ac")

    # ==================================================================
    # 连点：运行控制
    # ==================================================================
    def _toggle_clicker(self, source: str = "ui"):
        # 防止"鼠标左键启停"被界面点击或自身注入事件二次触发
        self._ck_guard_until = time.time() + 0.35
        if self.clicker.running:
            self.clicker.stop()
            self._refresh_ck_banner()
            if hasattr(self, "ck_stats"):
                self.ck_stats["count"].configure(text=str(self.clicker.stats.get("count", 0)))
            self._log("连点已停止")
            return

        cfg = self._collect_cfg()
        self.cfg = cfg
        ck = dict(cfg.get("clicker", {}))
        hwnd = None
        selected = self.window_menu.get()
        if selected and selected != AUTO_WINDOW:
            hwnd = window.find_window(selected)
        ck["hwnd"] = hwnd
        # 只有确实找到窗口时才谈"前台保护"，否则开关无意义
        ck["require_foreground"] = bool(ck.get("require_foreground", True)) and bool(hwnd)
        if not hwnd:
            self._log("没找到游戏窗口：连点将在全局可用（请自己确认光标位置）")

        self.clicker.start(ck)
        self._refresh_ck_banner()
        self._log(f"连点已启动（{self.ck_mode.get()} · {self.ck_button.get()} · "
                  f"{self.ck_rate_hint.cget('text')}）")

    # ==================================================================
    # 全停
    # ==================================================================
    def _stop_all_backend(self) -> bool:
        """
        只做"停"这个动作，一个 Tk 控件都不碰。

        拆出来是为了两处复用：
          - 急停（可能从热键线程来）
          - 关闭窗口（_on_close）
        界面收尾交给调用方，因为那必须在主线程做。

        返回值：True 表示当场停掉了一次正在进行的录制，调用方要做收尾。
        """
        try:
            self.stop_event.set()
            self.pause_event.clear()
        except Exception:
            pass
        if self.clicker.running:
            self.clicker.stop()
        if self.player and self.player.is_alive():
            self.player.stop()
        stopped_recording = False
        if self.recorder and self.recorder.is_alive():
            self.recorder.stop()
            stopped_recording = True
        if self.runner and self.runner.is_alive():
            self.runner.stop()
        return stopped_recording

    def _emergency_stop(self):
        self._log("触发一键急停：停止所有功能并释放按键")
        if self._stop_all_backend():
            self._finish_record()
        try:
            inputs.release_all()
        except Exception:
            pass
        self._refresh_ck_banner()
        self.macro_play_btn.configure(text="▶  回放选中宏（F11）", fg_color="#17352e", text_color=ACCENT)

    # ==================================================================
    # 轮询刷新
    # ==================================================================
    def _poll(self):
        try:
            while True:
                line = self.log_queue.get_nowait()
                self._append_log(line)
        except queue.Empty:
            pass

        # 后台线程事件（脚本高亮/结果/结束）统一在这里落到界面
        try:
            while True:
                event = self.ui_events.get_nowait()
                kind = event[0]
                if kind == "step":
                    self._highlight_step(event[1])
                elif kind == "result":
                    self._show_step_result(event[1], event[2])
                elif kind == "done":
                    self._script_done()
                elif kind == "macro_round":
                    self.macro_status.configure(text=f"回放中：第 {event[1]} 轮", text_color=ACCENT)
                elif kind == "toggle_clicker":
                    if time.time() >= getattr(self, "_ck_guard_until", 0):
                        self._toggle_clicker("mouse")
                elif kind == "hotkey":
                    self._dispatch_hotkey(event[1])
        except queue.Empty:
            pass

        running = bool(self.engine_thread and self.engine_thread.is_alive())
        if running and self.engine is not None:
            stats = self.engine.stats
            elapsed = time.time() - stats["started_at"]
            minutes, seconds = divmod(int(elapsed), 60)
            runtime = f"{minutes}分{seconds:02d}秒"
            rounds = f"{stats['entry_clicks']}局"
            presses = f"{stats['skill_presses']}次"
            # 脏检查：值没变就不碰控件，减少无谓重绘
            if self._ui_last.get("runtime") != runtime:
                self.stat_values["runtime"].configure(text=runtime)
                self._ui_last["runtime"] = runtime
            if self._ui_last.get("rounds") != rounds:
                self.stat_values["rounds"].configure(text=rounds)
                self._ui_last["rounds"] = rounds
            if self._ui_last.get("presses") != presses:
                self.stat_values["presses"].configure(text=presses)
                self._ui_last["presses"] = presses
            if self.pause_event.is_set():
                self.status_label.configure(text="已暂停", text_color=WARN)
                self.status_dot.configure(text_color=WARN)
            else:
                self.status_label.configure(text=f"运行中 {minutes:02d}:{seconds:02d}", text_color=ACCENT)
                self.status_dot.configure(text_color=ACCENT)
        elif not running and self.main_button.cget("text").startswith("■"):
            self._set_running_ui(False)
            self._log("引擎已停止")

        # 连点统计（实际频率 = 次数 / 运行秒数）
        if self.clicker.running:
            count = self.clicker.stats.get("count", 0)
            started = self.clicker.stats.get("started_at") or time.time()
            elapsed = max(0.001, time.time() - started)
            if self._ui_last.get("ck_count") != count:
                self.ck_stats["count"].configure(text=str(count))
                self._ui_last["ck_count"] = count
            minutes, seconds = divmod(int(elapsed), 60)
            # 时长和速率每 500ms 才刷新一次，避免高频 string 分配
            now_ms = int(time.time() * 1000)
            if now_ms - self._ui_last.get("ck_ts", 0) >= 500:
                self.ck_stats["elapsed"].configure(text=f"{minutes:02d}:{seconds:02d}")
                self.ck_stats["rate"].configure(text=f"{count / elapsed:.0f}")
                self._ui_last["ck_ts"] = now_ms
        elif self.ck_banner.cget("text").startswith("■"):
            # 走到这里 = 不是手动停的（手动停当场就刷了），说明是次数/时长到点自动收工
            reason = self.clicker.stats.get("stop_reason", "")
            count = self.clicker.stats.get("count", 0)
            self._refresh_ck_banner()
            if reason == "repeat":
                self._log(f"连点已点满 {count} 次，自动停止")
            elif reason == "timeout":
                self._log(f"连点已到最长时长，自动停止（共 {count} 次）")

        # 回放状态
        if self.player and not self.player.is_alive() and self.macro_play_btn.cget("text").startswith("■"):
            self.macro_play_btn.configure(text="▶  回放选中宏（F11）", fg_color="#17352e", text_color=ACCENT)
            self.macro_status.configure(text="回放已结束", text_color=DIM)

        self.after(self._poll_interval_ms, self._poll)

    # ==================================================================
    # 日志
    # ==================================================================
    def _setup_logging(self):
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        handler = QueueHandler(self.log_queue)
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        root.handlers = [handler]

    def _append_log(self, line: str):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", line + "\n")
        total = int(self.log_box.index("end-1c").split(".")[0])
        if total > 100:
            self.log_box.delete("1.0", f"{total - 100}.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _log(self, message: str):
        logging.getLogger("app").info(message)

    # ==================================================================
    # 热键
    # ==================================================================
    def _register_hotkeys(self):
        try:
            import keyboard
        except Exception:
            self._log("未找到 keyboard 库，热键不可用，请点按钮控制")
            return
        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass

        hotkeys = self.cfg.get("hotkeys", {})
        bindings = [
            ("clicker_toggle", "连点启停"),
            ("script_toggle", "图色脚本启停"),
            ("macro_record", "宏录制"),
            ("macro_play", "宏回放"),
            ("pause_resume", "挂机暂停/继续"),
            ("emergency_stop", "一键急停"),
        ]
        ok, failed = [], []
        for key, label in bindings:
            combo = str(hotkeys.get(key, "")).strip()
            if not combo:
                continue
            if combo.lower() == "mouse_left":
                ok.append(f"鼠标左键 {label}（钩子）")
                continue
            try:
                # 钩子线程里绝对不能碰 Tk：只往队列塞事件，由主线程 _poll 派发
                keyboard.add_hotkey(combo, lambda k=key: self.ui_events.put(("hotkey", k)))
                ok.append(f"{_hk_pretty(combo)} {label}")
            except Exception as exc:
                failed.append(f"{combo}({exc})")
        if ok:
            self._log("热键已注册：" + "，".join(ok))
        if failed:
            self._log("以下热键注册失败：" + "，".join(failed))
        self._start_mouse_hotkey_if_needed()

    def _start_mouse_hotkey_if_needed(self):
        """配置里连点启停键是 mouse_left 时，常驻一个低级鼠标钩子；否则关掉。"""
        combo = str(self.cfg.get("hotkeys", {}).get("clicker_toggle", "")).strip().lower()
        want = combo == "mouse_left"
        if not want:
            if self.mouse_hotkey:
                self.mouse_hotkey.stop()
                self.mouse_hotkey = None
            return
        if self.mouse_hotkey and self.mouse_hotkey.is_alive():
            return
        try:
            root = self.winfo_toplevel().winfo_id()
            root = ctypes.windll.user32.GetAncestor(root, 2) or root
        except Exception:
            root = None
        self.mouse_hotkey = mouse_hotkey.MouseHotkey(
            on_trigger=lambda: self.ui_events.put(("toggle_clicker",)),
            ignore_hwnd=root,
            log=logging.getLogger("app"))
        self.mouse_hotkey.start()

    def _toggle_record_hotkey(self):
        # 热键回调里要先把录制按钮状态和实际线程对齐
        self._toggle_record()

    # ------------------------------------------------------------------
    # 热键派发（一律在主线程执行）
    # ------------------------------------------------------------------
    def _dispatch_hotkey(self, key: str):
        """把队列里的热键事件落到具体动作。keyboard 钩子线程只负责塞队列。"""
        if key == "clicker_toggle":
            self._toggle_clicker("hotkey")
        elif key == "script_toggle":
            self._script_toggle("hotkey")
        elif key == "macro_record":
            self._toggle_record_hotkey()
        elif key == "macro_play":
            self._toggle_play_macro()
        elif key == "pause_resume":
            self._toggle_pause()
        elif key == "emergency_stop":
            self._emergency_stop()
            self._log("热键触发一键急停")

    # ------------------------------------------------------------------
    # 关闭窗口时的收尾
    # ------------------------------------------------------------------
    def _on_close(self):
        """
        点右上角 × 时按配置分流：

        - close_action = "exit"：真正退出，停线程、松按键、销毁窗口；
        - close_action = "minimize"：只最小化到任务栏，后台任务照常跑，
          点任务栏图标即可恢复（不碰任何线程/按键，避免误停挂机）。
        """
        try:
            close_action = (self.cfg.get("settings", {}) or {}).get("close_action", "exit")
        except Exception:
            close_action = "exit"

        if close_action == "minimize":
            self.iconify()
            self._log("已最小化到任务栏，后台继续运行（点任务栏图标恢复）")
            return

        self._log("正在关闭：停止所有任务并释放按键")
        try:
            self._stop_all_backend()
        except Exception:
            pass
        try:
            import keyboard
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass
        if self.mouse_hotkey:
            try:
                self.mouse_hotkey.stop()
            except Exception:
                pass
            self.mouse_hotkey = None
        try:
            inputs.release_all()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass


def main():
    app = App()
    # 点右上角 × 时走收尾流程（停线程、松按键），而不是直接销毁窗口
    app.protocol("WM_DELETE_WINDOW", app._on_close)
    app.mainloop()


if __name__ == "__main__":
    main()

