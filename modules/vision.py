# -*- coding: utf-8 -*-
"""
视觉模块：屏幕截图 + 模板匹配。

截图用 mss（比 PIL.ImageGrab 快，单帧 5~15ms，适合每 0.4 秒轮询一次）。
匹配用 OpenCV 归一化相关系数（TM_CCOEFF_NORMED），对亮度变化不敏感，
分数 0~1，0.85 以上基本就是同一个按钮。

额外做了两件事：
1. 中文路径兼容：cv2.imread 读不了中文路径，改成 np.fromfile + imdecode；
2. 多尺度匹配：窗口被缩放后按钮大小会变，按 0.9/1.0/1.1 三档匹配再取最高分。
"""
from __future__ import annotations

import json
import logging
import os
import time

import ctypes
from ctypes import wintypes

import cv2
import numpy as np

from . import config as cfg_module


logger = logging.getLogger(__name__)


class ScreenGrabber:
    """屏幕截图器（mss 实例不是线程安全的，只在本线程使用）。"""

    def __init__(self):
        import mss
        self._sct = mss.mss()

    def grab(self, bbox: tuple[int, int, int, int] | None = None) -> np.ndarray:
        """
        截取屏幕区域，返回 BGR 数组。
        bbox = (left, top, right, bottom)，None 表示整个主屏。
        """
        if bbox is None:
            monitor = self._sct.monitors[1]      # monitors[0] 是所有显示器拼起来的虚拟桌面
            region = {
                "left": monitor["left"],
                "top": monitor["top"],
                "width": monitor["width"],
                "height": monitor["height"],
            }
        else:
            left, top, right, bottom = bbox
            region = {
                "left": int(left),
                "top": int(top),
                "width": max(1, int(right - left)),
                "height": max(1, int(bottom - top)),
            }
        raw = np.array(self._sct.grab(region))
        return cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def capture_window_client(hwnd: int) -> np.ndarray | None:
    """
    抓窗口的**客户区**（不含标题栏和边框），返回 BGR 数组；抓不到返回 None。

    为什么不用 mss 截屏幕：mss 只能截"屏幕上此刻显示的东西"，本程序窗口挡在前面
    就会抓到本程序自己；PrintWindow 是让窗口自己往内存里重画一遍，被遮挡也不影响。

    已知限制：独占全屏的 DirectX 游戏抓不到（系统层面就不给画），这种情况
    调用方应该回退到"全屏框选"。抓出来几乎纯色（全黑）时也按失败处理。
    """
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    if not hwnd or not user32.IsWindow(hwnd):
        return None

    wr = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(wr)):
        return None
    w, h = int(wr.right - wr.left), int(wr.bottom - wr.top)
    if w <= 0 or h <= 0:
        return None

    cr = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(cr))
    cw, ch = int(cr.right - cr.left), int(cr.bottom - cr.top)
    if cw <= 0 or ch <= 0:
        return None

    # 客户区左上角在窗口里的偏移（有标题栏时就是标题栏高度）
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    ox, oy = int(pt.x - wr.left), int(pt.y - wr.top)

    hdc = user32.GetWindowDC(hwnd)
    if not hdc:
        return None
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    old = gdi32.SelectObject(mem, bmp)
    bgr = None
    try:
        user32.PrintWindow(hwnd, mem, 2)       # 2 = PW_RENDERFULLCONTENT，能抓部分硬件加速窗口
        bi = _BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bi.biWidth = w
        bi.biHeight = -h                       # 负数 = 自顶向下，省一次翻转
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0                   # BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(bi), 0)
        raw = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)
        bgr = cv2.cvtColor(raw, cv2.COLOR_BGRA2BGR)
    except Exception:
        bgr = None
    finally:
        try:
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(hwnd, hdc)
        except Exception:
            pass

    if bgr is None or bgr.size == 0:
        return None

    crop = bgr[oy:oy + ch, ox:ox + cw]
    if crop.size == 0:
        return None
    # 全黑/纯色 = PrintWindow 没画出来（独占全屏常见），当作失败
    if float(crop.std()) < 1.0:
        return None
    return crop.copy()


def imread_unicode(path: str) -> np.ndarray | None:
    """读取图片，兼容中文/空格路径。"""
    if not os.path.exists(path):
        return None
    data = np.fromfile(path, dtype=np.uint8)
    if data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def imwrite_unicode(path: str, image: np.ndarray) -> bool:
    """保存图片，兼容中文/空格路径。扩展名不认识时返回 False 而不是抛异常。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    ext = os.path.splitext(path)[1] or ".png"
    try:
        ok, buffer = cv2.imencode(ext, image)
    except cv2.error:
        return False
    if not ok:
        return False
    buffer.tofile(path)
    return True


class TemplateCache:
    """
    模板缓存：只按"改动时间"重新读盘，
    这样你替换了 templates 里的图，不用重启脚本就能生效。
    """

    def __init__(self):
        self._cache: dict[str, tuple[float, np.ndarray]] = {}

    def get(self, path: str) -> np.ndarray | None:
        try:
            abs_path = cfg_module.resolve_path(path)
        except ValueError:
            # 脚本里写了 ../ 这类越界模板路径：拒绝读盘，别让任意文件进内存
            logger.warning("[安全] 模板路径越界，拒绝读取：%s", path)
            return None
        if not os.path.exists(abs_path):
            return None
        mtime = os.path.getmtime(abs_path)
        cached = self._cache.get(abs_path)
        if cached and cached[0] == mtime:
            return cached[1]
        image = imread_unicode(abs_path)
        if image is None:
            return None
        self._cache[abs_path] = (mtime, image)
        return image


def find_best(screen: np.ndarray, template: np.ndarray,
              threshold: float = 0.85,
              scales: tuple[float, ...] = (1.0,)) -> tuple[int, int, int, int, float, float] | None:
    """
    在 screen 中找 template，返回 (中心x, 中心y, 宽, 高, 分数, 使用尺度)。
    分数低于 threshold 时仍然返回（方便日志里看到"差一点"），由调用方判断是否采用。
    """
    if screen is None or template is None:
        return None
    screen_h, screen_w = screen.shape[:2]
    best = None

    for scale in scales:
        if abs(scale - 1.0) < 1e-6:
            tpl = template
        else:
            tpl = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        tpl_h, tpl_w = tpl.shape[:2]
        if tpl_h < 4 or tpl_w < 4 or tpl_h > screen_h or tpl_w > screen_w:
            continue
        result = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        center_x = max_loc[0] + tpl_w // 2
        center_y = max_loc[1] + tpl_h // 2
        # 相关系数 + 逐像素色差 取更小值：既要求"形状像"，也要求"颜色像"
        mad = _mad_score(screen, template, center_x, center_y, tpl_w, tpl_h, scale)
        score = min(float(max_val), mad)
        if best is None or score > best[4]:
            best = (center_x, center_y, tpl_w, tpl_h, score, float(scale))

    if best is not None and best[4] < threshold:
        # 分数不够也返回，日志里能看出"接近但没到阈值"，方便调阈值
        return best
    return best


def _mad_score(screen: np.ndarray, template: np.ndarray,
               cx: int, cy: int, w: int, h: int, scale: float) -> float:
    """
    逐像素平均绝对误差校验：1 - 平均色差/255，越接近 1 越像。

    为什么需要它：TM_CCOEFF_NORMED 对"大面积纯色"不敏感。
    白色聊天窗里找一个淡黄色按钮模板，相关系数能虚高到 0.97，于是脚本以为
    "开始游戏按钮出现了"，去点一个根本不存在的位置 —— 这就是"判断错误"。
    加一道色差校验后，纯色/错窗口的虚高匹配会被直接打回。
    """
    tpl = template if abs(scale - 1.0) < 1e-6 else cv2.resize(template, (w, h),
                                                             interpolation=cv2.INTER_AREA)
    x1, y1 = cx - w // 2, cy - h // 2
    x2, y2 = x1 + w, y1 + h
    if x1 < 0 or y1 < 0 or x2 > screen.shape[1] or y2 > screen.shape[0]:
        return 0.0
    patch = screen[y1:y2, x1:x2]
    if patch.shape[:2] != tpl.shape[:2]:
        return 0.0
    diff = np.abs(patch.astype(np.int16) - tpl.astype(np.int16))
    return float(1.0 - diff.mean() / 255.0)


# ---------------------------------------------------------------------------
# 模板尺寸元信息（v1.6）：换分辨率自动缩放
#   模板旁边存一个 xxx.png.meta.json，记下"截它的时候客户区多大"。
#   找图时按 当前客户区宽 / 录制宽 算缩放比，不用再手动调尺度。
# ---------------------------------------------------------------------------
def template_meta_path(path: str) -> str:
    return cfg_module.resolve_path(path) + ".meta.json"


def save_template_meta(path: str, client_w: int, client_h: int,
                       tpl_w: int, tpl_h: int) -> bool:
    """记下截图时的客户区尺寸；拿不到窗口就写 0，表示"不知道，别自动缩放"。"""
    try:
        data = {
            "client_w": int(client_w or 0),
            "client_h": int(client_h or 0),
            "tpl_w": int(tpl_w or 0),
            "tpl_h": int(tpl_h or 0),
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        with open(template_meta_path(path), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        return True
    except Exception:
        return False


def load_template_meta(path: str) -> dict | None:
    try:
        with open(template_meta_path(path), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def auto_scales(path: str, cur_client_w: int,
                fallback: tuple[float, ...] = (0.95, 1.0, 1.05)) -> tuple[float, ...]:
    """按元信息算缩放档位。

    - 没有 meta、或 meta 里没记尺寸、或客户区宽度没变 → 用步骤里原来的档位；
    - 尺寸变了 → 以 base = 当前宽/录制宽 为中心取三档（±4%），
      覆盖窗口边框、标题栏、DPI 取整带来的零点几像素误差。
    """
    meta = load_template_meta(path) or {}
    try:
        rec_w = int(meta.get("client_w") or 0)
    except Exception:
        rec_w = 0
    if not rec_w or not cur_client_w or abs(int(cur_client_w) - rec_w) < 2:
        return tuple(float(s) for s in fallback)
    base = float(cur_client_w) / float(rec_w)
    return tuple(round(base * s, 4) for s in (0.96, 1.0, 1.04))


def crop_region(image: np.ndarray, region: list[int] | tuple[int, int, int, int] | None):
    """按 [x1, y1, x2, y2] 裁剪客户区截图，返回 (裁剪图, 偏移x, 偏移y)。"""
    if not region:
        return image, 0, 0
    x1, y1, x2, y2 = [int(v) for v in region]
    height, width = image.shape[:2]
    x1 = max(0, min(x1, width - 1))
    y1 = max(0, min(y1, height - 1))
    x2 = max(x1 + 1, min(x2, width))
    y2 = max(y1 + 1, min(y2, height))
    return image[y1:y2, x1:x2], x1, y1


# ======================================================================
# 找色 / 帧差（P1 图色脚本用）
# ======================================================================
def parse_color(value) -> tuple[int, int, int] | None:
    """
    把 "#2fd6b0" / "47,214,176" / [47,214,176] 统一解析成 (B, G, R)。
    OpenCV 的图是 BGR 顺序，这里顺手换好，调用方不用操心。
    """
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        r, g, b = [int(v) for v in value[:3]]
        return max(0, min(255, b)), max(0, min(255, g)), max(0, min(255, r))
    if not isinstance(value, str):
        return None
    text = value.strip().lstrip("#")
    if len(text) == 6:
        try:
            r = int(text[0:2], 16)
            g = int(text[2:4], 16)
            b = int(text[4:6], 16)
            return b, g, r
        except ValueError:
            return None
    parts = [p for p in text.replace("，", ",").split(",") if p.strip()]
    if len(parts) == 3:
        try:
            r, g, b = [int(float(p)) for p in parts]
            return max(0, min(255, b)), max(0, min(255, g)), max(0, min(255, r))
        except ValueError:
            return None
    return None


def find_color(image: np.ndarray, colors, tolerance: int = 12,
               mode: str = "ratio", min_ratio: float = 0.3) -> dict:
    """
    在截图里找颜色。

    参数：
        colors     颜色列表，支持 "#rrggbb" 或 [r,g,b]
        tolerance  单通道容差（0~255），越大越宽松
        mode       ratio=按占比判读（血条/读条）；exact/nearest=只要有一片命中就算找到
        min_ratio  ratio 模式下的判定门槛（0~1）

    返回：
        {"hit": bool, "ratio": float, "count": int, "cx","cy","width","height": ...,
         "color": 命中的那个颜色, "colors": 每个颜色的占比}

    为什么要有 ratio 模式：血条、技能冷却遮罩这类东西"颜色永远在"，
    区别只是"占多少"，只判断有没有颜色会一直命中。
    """
    result = {"hit": False, "ratio": 0.0, "count": 0, "cx": 0, "cy": 0,
              "width": 0, "height": 0, "color": None, "colors": []}
    if image is None or image.size == 0 or not colors:
        return result

    height, width = image.shape[:2]
    total = float(height * width)
    image_i16 = image.astype(np.int16)
    best = None

    for raw in colors:
        bgr = parse_color(raw)
        if bgr is None:
            continue
        diff = np.abs(image_i16 - np.array(bgr, dtype=np.int16))
        mask = np.all(diff <= int(tolerance), axis=2)
        count = int(mask.sum())
        ratio = count / total if total else 0.0
        result["colors"].append({"color": raw, "ratio": round(ratio, 4), "count": count})
        if best is None or ratio > best["ratio"]:
            ys, xs = np.nonzero(mask)
            cx = int(xs.mean()) if count else 0
            cy = int(ys.mean()) if count else 0
            box_w = int(xs.max() - xs.min() + 1) if count else 0
            box_h = int(ys.max() - ys.min() + 1) if count else 0
            best = {"ratio": ratio, "count": count, "cx": cx, "cy": cy,
                    "width": box_w, "height": box_h, "color": raw}

    if best is None:
        return result

    result.update(best)
    if mode == "ratio":
        result["hit"] = best["ratio"] >= float(min_ratio)
    else:                       # exact / nearest：有一片就行
        result["hit"] = best["count"] > 0
    return result


def fit_width(image: np.ndarray, max_width: int = 1280) -> np.ndarray:
    """把图按比例缩到不超过 max_width 宽；用来存失败现场，别让一张 PNG 五兆。"""
    if image is None or image.size == 0:
        return image
    height, width = image.shape[:2]
    if width <= 0 or max_width <= 0 or width <= max_width:
        return image
    scale = max_width / float(width)
    return cv2.resize(image, (max_width, max(1, int(round(height * scale)))),
                      interpolation=cv2.INTER_AREA)


def frame_diff(prev: np.ndarray, cur: np.ndarray) -> float:
    """
    两帧的平均灰度差（0~255）。
    "画面稳定"判断用它：差值连续低于阈值，说明转场/加载结束了。
    """
    if prev is None or cur is None:
        return 255.0
    if prev.shape != cur.shape:
        return 255.0
    a = cv2.cvtColor(prev, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(cur, cv2.COLOR_BGR2GRAY)
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())
