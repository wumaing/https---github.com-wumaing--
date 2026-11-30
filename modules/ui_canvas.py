# -*- coding: utf-8 -*-
"""
屏幕画布 ScreenCanvas：把当前窗口的客户区截图贴到界面上，直接在图上看、点、拖。

这是 v1.6「可视化」的核心组件，替掉原来那些"输两个数字"的盲操作：
    - 识别区域 ROI：以前是 [0, 0, 1920, 1080] 四个数，现在是截图上的一只框，能拖能改；
    - 点击位置：以前是 X=1425 Y=930，现在是截图上的一个十字，点哪儿是哪儿；
    - 步骤顺序：以后（P1）在画布上连线。

三种用法：
    ScreenCanvas(mode="view")   只显示 + 画标记，配合 set_marks() 用；
    ScreenCanvas(mode="point")  左键点一下 → on_pick_point(cx, cy)（客户区坐标）；
    ScreenCanvas(mode="roi")    左键拖一个框 → on_pick_roi(x1, y1, x2, y2)。

坐标约定：对外一律是**客户区坐标**（左上角 0,0），和脚本、宏里的坐标语义一致；
画布内部按显示比例换算，缩放只影响显示，不改数据。
"""
from __future__ import annotations

import tkinter as tk

import customtkinter as ctk
from PIL import Image, ImageTk

from . import vision

FONT = "Microsoft YaHei UI"

BG = "#0a0f16"
CANVAS_BG = "#141a24"     # 和卡片同色：图比画布窄时露出的边不显得突兀
LINE = "#26303f"
TEXT = "#e6edf7"
MUTED = "#8a97ac"
DIM = "#5d6a7e"
ACCENT = "#2fd6b0"
WARN = "#ffb020"


class ScreenCanvas(ctk.CTkFrame):
    """
    hwnd_getter：无参函数，返回当前要看的窗口句柄（可能返回 None）。
    width：画布显示宽度（像素），高度按客户区比例自动算，最高 max_height。
    """

    def __init__(self, parent, hwnd_getter=None, width: int = 430, max_height: int = 300,
                 mode: str = "view", on_pick_point=None, on_pick_roi=None,
                 on_roi_moved=None, **kwargs):
        super().__init__(parent, fg_color="transparent", **kwargs)
        self.hwnd_getter = hwnd_getter
        self.disp_w = int(width)
        self.max_height = int(max_height)
        self.mode = mode
        self.on_pick_point = on_pick_point
        self.on_pick_roi = on_pick_roi
        self.on_roi_moved = on_roi_moved

        self.shot = None            # 原尺寸客户区截图（BGR）
        self.scale = 1.0            # 显示比例 = display_w / shot_w
        self.marks: list[dict] = []
        self._photo = None          # 必须留引用，否则被 GC 掉图就白了
        self._disp_size = (self.disp_w, int(self.disp_w * 0.5625))
        self._drag = None           # 拖动中的临时状态
        self._live_box = None       # 拖框过程中的临时矩形 id
        self._hover_xy = None       # 鼠标所在的客户区坐标（用来显示读数）

        # ---- 工具条 ----
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=2, pady=(0, 4))
        self.title = ctk.CTkLabel(bar, text="画面", font=(FONT, 11), text_color=MUTED, anchor="w")
        self.title.pack(side="left")
        self.info = ctk.CTkLabel(bar, text="", font=(FONT, 10), text_color=DIM, anchor="w")
        self.info.pack(side="left", padx=(8, 0))
        self.refresh_btn = ctk.CTkButton(
            bar, text="刷新截图", width=68, height=24, corner_radius=6, font=(FONT, 11),
            fg_color="#101720", hover_color="#182231", text_color=MUTED,
            border_width=1, border_color=LINE, command=self.refresh)
        self.refresh_btn.pack(side="right")

        # ---- 画布 ----
        self.canvas = tk.Canvas(self, width=self.disp_w, height=self._disp_size[1],
                                bg=CANVAS_BG, highlightthickness=1, highlightbackground=LINE,
                                cursor="crosshair" if mode in ("point", "roi") else "arrow")
        self.canvas.pack(fill="x")
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda e: self._set_hover(None))

        self._blank("点「刷新截图」抓一张当前窗口")

    # ==================================================================
    # 对外接口
    # ==================================================================
    def set_mode(self, mode: str, hint: str = ""):
        """切交互模式：view / point / roi。hint 会显示在画布左上角。"""
        self.mode = mode
        self.canvas.configure(cursor="crosshair" if mode in ("point", "roi") else "arrow")
        self._hint = hint
        self.redraw()

    def set_marks(self, marks: list[dict] | None):
        """marks 里每项：{"kind": "roi"/"point"/"text", ...}，见 _draw_marks。"""
        self.marks = list(marks or [])
        self.redraw()

    def refresh(self, quiet: bool = False):
        """重新抓一张当前窗口客户区。抓不到就保留旧图并提示。"""
        hwnd = self.hwnd_getter() if self.hwnd_getter else None
        if not hwnd:
            if not quiet:
                self._blank("还没选窗口：先在顶栏选一个窗口")
            return False
        shot = vision.capture_window_client(hwnd)
        if shot is None:
            if not quiet:
                self._blank("这个窗口抓不到画面（独占全屏？）\n改用下面的「全屏框选」")
            return False
        self.shot = shot
        self.redraw()
        return True

    def client_size(self) -> tuple[int, int] | None:
        if self.shot is None:
            return None
        h, w = self.shot.shape[:2]
        return w, h

    # ==================================================================
    # 绘制
    # ==================================================================
    def _blank(self, text: str):
        c = self.canvas
        c.delete("all")
        w = self.disp_w
        h = max(120, self._disp_size[1])
        c.configure(height=h)
        c.create_text(w // 2, h // 2, text=text, fill=DIM, font=(FONT, 11),
                      justify="center", width=w - 20)
    def redraw(self):
        c = self.canvas
        c.delete("all")
        if self.shot is None:
            self._blank("点「刷新截图」抓一张当前窗口")
            return

        h, w = self.shot.shape[:2]
        self.scale = self.disp_w / float(w)
        dh = max(60, int(h * self.scale))
        if dh > self.max_height:                     # 太高就按高度回缩
            dh = self.max_height
            self.scale = dh / float(h)
            dw = int(w * self.scale)
        else:
            dw = self.disp_w
        self._disp_size = (dw, dh)
        c.configure(width=dw, height=dh)

        img = Image.fromarray(self.shot[:, :, ::-1])          # BGR → RGB
        if (dw, dh) != (w, h):
            img = img.resize((dw, dh), Image.LANCZOS)
        self._photo = ImageTk.PhotoImage(img)
        c.create_image(0, 0, anchor="nw", image=self._photo)

        self.info.configure(text=f"{w}×{h} · 显示 {int(self.scale * 100)}%")
        self._draw_marks()

        hint = getattr(self, "_hint", "")
        if hint:
            # 提示放左下角：顶部要留给 ROI 框的"识别区域"标签，别打架
            c.create_text(8, self._disp_size[1] - 6, text=hint, anchor="sw",
                          fill=ACCENT, font=(FONT, 10, "bold"))
        self._paint_hover()

    def _draw_marks(self):
        c = self.canvas
        for m in self.marks:
            kind = m.get("kind")
            color = m.get("color", ACCENT)
            label = m.get("label", "")
            if kind == "roi":
                box = m.get("box")
                if not box or len(box) != 4:
                    continue
                x1, y1 = self._to_canvas(box[0], box[1])
                x2, y2 = self._to_canvas(box[2], box[3])
                c.create_rectangle(x1, y1, x2, y2, outline=color, width=2)
                if label:
                    c.create_text(x1 + 4, max(2, y1 - 9), text=label, anchor="w",
                                  fill=color, font=(FONT, 9, "bold"))
            elif kind == "point":
                xy = m.get("xy")
                if not xy:
                    continue
                x, y = self._to_canvas(xy[0], xy[1])
                r = 11
                c.create_line(x - r, y, x + r, y, fill=color, width=2)
                c.create_line(x, y - r, x, y + r, fill=color, width=2)
                c.create_oval(x - 3, y - 3, x + 3, y + 3, outline=color, fill=color)
                # 十字就够醒目了，不再写字：字会压住按钮本身的文字
            elif kind == "text":
                xy = m.get("xy")
                if not xy:
                    continue
                x, y = self._to_canvas(xy[0], xy[1])
                c.create_text(x, y, text=label, anchor="nw", fill=color,
                              font=(FONT, 9))

    # ==================================================================
    # 坐标换算
    # ==================================================================
    def _to_canvas(self, cx: float, cy: float) -> tuple[float, float]:
        return cx * self.scale, cy * self.scale

    def _to_client(self, x: float, y: float) -> tuple[int, int]:
        s = self.scale or 1.0
        cw, ch = self.client_size() or (10 ** 6, 10 ** 6)
        return (max(0, min(cw, int(round(x / s)))), max(0, min(ch, int(round(y / s)))))

    def _set_hover(self, xy):
        self._hover_xy = xy
        self._paint_hover()

    def _paint_hover(self):
        """只重画右下角那个坐标读数，不动整张图（整张重绘会闪）。"""
        c = self.canvas
        c.delete("hover")
        if not self._hover_xy:
            return
        c.create_text(self._disp_size[0] - 6, self._disp_size[1] - 4,
                      text=f"({self._hover_xy[0]}, {self._hover_xy[1]})", anchor="se",
                      fill="#c6d3e6", font=(FONT, 9), tags="hover")

    # ==================================================================
    # 鼠标交互
    # ==================================================================
    def _on_motion(self, event):
        if self.shot is None:
            return
        self._set_hover(self._to_client(event.x, event.y))

    def _on_press(self, event):
        if self.shot is None:
            return
        cx, cy = self._to_client(event.x, event.y)

        if self.mode == "point":
            if self.on_pick_point:
                self.on_pick_point(cx, cy)
            return

        if self.mode == "roi":
            self._drag = {"kind": "new", "x0": event.x, "y0": event.y}
            self._live_box = self.canvas.create_rectangle(
                event.x, event.y, event.x, event.y, outline=ACCENT, width=2, dash=(4, 2))
            return

        # view 模式：如果按在某个 ROI 框内部，就拖它（可视化微调）
        hit = self._hit_roi(cx, cy)
        if hit is not None:
            box = hit["box"]
            self._drag = {"kind": "move", "mark": hit, "gx": cx, "gy": cy,
                          "box0": list(box)}

    def _on_drag(self, event):
        if self._drag is None:
            return
        if self._drag["kind"] == "new":
            if self._live_box:
                self.canvas.coords(self._live_box, self._drag["x0"], self._drag["y0"],
                                   event.x, event.y)
            return
        if self._drag["kind"] == "move":
            cx, cy = self._to_client(event.x, event.y)
            dx, dy = cx - self._drag["gx"], cy - self._drag["gy"]
            x1, y1, x2, y2 = self._drag["box0"]
            cw, ch = self.client_size() or (10 ** 6, 10 ** 6)
            # 整体平移，撞边就不动（保证不出界）
            if x1 + dx < 0 or x2 + dx > cw:
                dx = 0
            if y1 + dy < 0 or y2 + dy > ch:
                dy = 0
            self._drag["mark"]["box"] = [x1 + dx, y1 + dy, x2 + dx, y2 + dy]
            self.redraw()

    def _on_release(self, event):
        if self._drag is None:
            return
        d, self._drag = self._drag, None

        if d["kind"] == "new":
            if self._live_box:
                self.canvas.delete(self._live_box)
                self._live_box = None
            x1, y1 = self._to_client(min(d["x0"], event.x), min(d["y0"], event.y))
            x2, y2 = self._to_client(max(d["x0"], event.x), max(d["y0"], event.y))
            if x2 - x1 < 6 or y2 - y1 < 6:            # 手抖点一下不算框
                self.redraw()
                return
            if self.on_pick_roi:
                self.on_pick_roi(x1, y1, x2, y2)
            else:
                self.redraw()
            return

        if d["kind"] == "move":
            if self.on_roi_moved:
                self.on_roi_moved(d["mark"].get("box"))
            else:
                self.redraw()

    def _hit_roi(self, cx: float, cy: float):
        """返回鼠标点命中的第一个 ROI 标记（后画的优先）。"""
        for m in reversed(self.marks):
            if m.get("kind") != "roi" or not m.get("box"):
                continue
            x1, y1, x2, y2 = m["box"]
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                return m
        return None
