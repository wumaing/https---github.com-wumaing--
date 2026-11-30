# -*- coding: utf-8 -*-
"""
界面里的屏幕框选工具。

两种用途：
    1. capture_region：框住一个按钮 → 存成 templates/xxx.png 模板；
    2. select_client_region：框一个区域 → 返回客户区坐标 ROI（图色脚本用）。

为什么不用 cv2.selectROI：
OpenCV 窗口对高 DPI 支持一般，4K 屏上容易被缩放导致选区偏移；
这里直接用 Tk 全屏画布显示"1:1 的原尺寸截图"，坐标和截图逐像素对应，不会偏。
"""
from __future__ import annotations

import ctypes
import os
import time
import tkinter as tk

import cv2
from PIL import Image, ImageTk

from . import config as cfg_module
from . import vision, window

FONT = "Microsoft YaHei UI"


def _select_box(parent, hint: str):
    """
    全屏截图 + 拖框，返回 (shot, box, vx, vy)。
    box=(x1,y1,x2,y2) 是截图内的局部坐标；vx/vy 是虚拟桌面左上角。
    取消返回 (None, None, 0, 0)。
    """
    user32 = ctypes.windll.user32
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)

    # 1) 先把自己藏起来，否则截到的就是本程序界面
    parent.withdraw()
    parent.update()
    time.sleep(0.45)

    grabber = vision.ScreenGrabber()
    shot = grabber.grab((vx, vy, vx + vw, vy + vh))
    grabber.close()

    rgb = cv2.cvtColor(shot, cv2.COLOR_BGR2RGB)
    photo = ImageTk.PhotoImage(Image.fromarray(rgb))

    # 2) 全屏画布，1:1 显示截图
    win = tk.Toplevel(parent)
    win.overrideredirect(True)
    win.geometry(f"{vw}x{vh}+{vx}+{vy}")
    win.attributes("-topmost", True)
    canvas = tk.Canvas(win, width=vw, height=vh, highlightthickness=0, bg="#000000", cursor="cross")
    canvas.pack(fill="both", expand=True)
    canvas.create_image(0, 0, anchor="nw", image=photo)
    canvas.create_text(vw // 2, 48, text=hint, fill="#2fd6b0", font=(FONT, 20, "bold"))
    canvas.create_text(vw // 2, 82, text="松开鼠标立即完成 · 按 Esc 取消",
                       fill="#8a97ac", font=(FONT, 13))

    state = {"x0": 0, "y0": 0, "rect": None, "box": None}

    def on_press(event):
        state["x0"], state["y0"] = event.x, event.y
        if state["rect"]:
            canvas.delete(state["rect"])
        state["rect"] = canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                outline="#2fd6b0", width=2)

    def on_move(event):
        if state["rect"] is None:
            return
        canvas.coords(state["rect"], state["x0"], state["y0"], event.x, event.y)

    def on_release(event):
        x1, y1 = min(state["x0"], event.x), min(state["y0"], event.y)
        x2, y2 = max(state["x0"], event.x), max(state["y0"], event.y)
        if x2 - x1 < 8 or y2 - y1 < 8:      # 误点一下不算数
            return
        state["box"] = (x1, y1, x2, y2)
        win.destroy()

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_move)
    canvas.bind("<ButtonRelease-1>", on_release)
    win.bind("<Escape>", lambda e: win.destroy())
    win.focus_force()
    try:
        win.grab_set()
    except Exception:
        pass
    win.wait_window()

    parent.deiconify()
    parent.lift()

    if not state["box"]:
        return None, None, 0, 0
    return shot, state["box"], vx, vy


def capture_region(parent, name: str, hint: str = "拖拽框住目标按钮",
                   hwnd: int | None = None) -> tuple[str | None, float]:
    """
    全屏框选并保存模板，返回 (保存路径, 自检匹配分数)。
    用户按 Esc 或点得太小时返回 (None, 0.0)。

    hwnd 用来记录"截图时客户区多大"：换分辨率后找图靠它自动缩放（v1.6）。
    """
    shot, box, _, _ = _select_box(parent, hint)
    if not shot.size or not box:
        return None, 0.0

    x1, y1, x2, y2 = box
    crop = shot[y1:y2, x1:x2]
    if crop.size == 0:
        return None, 0.0

    out_path = os.path.join(cfg_module.BASE_DIR, "templates", f"{name}.png")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if not vision.imwrite_unicode(out_path, crop):
        return None, 0.0

    # 记尺寸：拿不到窗口就写 0，找图时退回"只试 0.95/1.0/1.05"
    client_w = client_h = 0
    if hwnd and window.is_alive(hwnd):
        try:
            client_w, client_h = window.get_client_size(hwnd)
        except Exception:
            client_w = client_h = 0
    vision.save_template_meta(out_path, client_w, client_h, crop.shape[1], crop.shape[0])

    # 自检：用刚保存的模板在同一张截图上再匹配一次
    found = vision.find_best(shot, crop, threshold=0.0, scales=(1.0,))
    score = float(found[4]) if found else 0.0
    return out_path, score


def select_client_region(parent, hwnd: int | None, hint: str = "拖拽框选一块区域"):
    """
    全屏框选，返回**客户区坐标** ROI：[x1, y1, x2, y2]；取消返回 None。
    没有指定窗口时，返回屏幕绝对坐标（和脚本里的全屏坐标一致）。
    """
    shot, box, vx, vy = _select_box(parent, hint)
    if not shot.size or not box:
        return None

    x1, y1, x2, y2 = box
    sx1, sy1 = x1 + vx, y1 + vy
    sx2, sy2 = x2 + vx, y2 + vy

    if hwnd and window.is_alive(hwnd):
        left, top, _, _ = window.client_bbox_screen(hwnd)
        cx1, cy1 = sx1 - left, sy1 - top
        cx2, cy2 = sx2 - left, sy2 - top
    else:
        cx1, cy1, cx2, cy2 = sx1, sy1, sx2, sy2

    return [int(cx1), int(cy1), int(cx2), int(cy2)]
