# -*- coding: utf-8 -*-
"""窗口抓屏（PrintWindow）：独占全屏抓不到时必须老实返回 None。

这里用假 Win32 顶替 ctypes.windll，把成功路径和各条失败路径都走一遍。
真实窗口抓图放到手工验收，因为测试机不一定有游戏窗口。
"""
from __future__ import annotations

import ctypes

import numpy as np
import pytest

from modules import vision


class _FakeWin32:
    def __init__(self, win=(0, 0, 400, 300), client=(0, 0, 400, 240),
                 client_origin=(0, 60), paint_w=400, paint_h=300, pattern="gradient"):
        self.win = win
        self.client = client
        self.client_origin = client_origin
        self.paint_w = paint_w
        self.paint_h = paint_h
        self.pattern = pattern
        self.rect_ok = True
        self.dc_ok = True
        self.calls = []

    # --- user32 ---
    def IsWindow(self, hwnd):
        return 1

    def GetWindowRect(self, hwnd, ref):
        if not self.rect_ok:
            return 0
        ref._obj.left, ref._obj.top, ref._obj.right, ref._obj.bottom = self.win
        return 1

    def GetClientRect(self, hwnd, ref):
        ref._obj.left, ref._obj.top, ref._obj.right, ref._obj.bottom = self.client
        return 1

    def ClientToScreen(self, hwnd, ref):
        ref._obj.x, ref._obj.y = self.client_origin
        return 1

    def GetWindowDC(self, hwnd):
        return 4321 if self.dc_ok else 0

    def PrintWindow(self, hwnd, mem, flags):
        self.calls.append(("PrintWindow", flags))
        return 1

    def ReleaseDC(self, hwnd, hdc):
        return 1

    # --- gdi32 ---
    def CreateCompatibleDC(self, hdc):
        return 11

    def CreateCompatibleBitmap(self, hdc, w, h):
        return 12

    def SelectObject(self, mem, bmp):
        return 13

    def DeleteObject(self, obj):
        return 1

    def DeleteDC(self, dc):
        return 1

    def GetDIBits(self, mem, bmp, start, lines, buf, bi_ref, usage):
        out = bytearray()
        for y in range(self.paint_h):
            for x in range(self.paint_w):
                if self.pattern == "black":
                    r = g = b = 0
                else:
                    r = (x * 3 + y * 7) % 256
                    g = (x + y * 2) % 256
                    b = (x * y) % 256
                out += bytes((b, g, r, 255))      # BGRA
        buf.raw = bytes(out)
        return self.paint_h


@pytest.fixture
def fake_win(monkeypatch):
    def install(**kwargs):
        fake = _FakeWin32(**kwargs)
        monkeypatch.setattr(ctypes, "windll",
                            type("W", (), {"user32": fake, "gdi32": fake})(),
                            raising=False)
        return fake
    return install


def test_capture_returns_client_area(fake_win):
    fake_win()
    img = vision.capture_window_client(12345)
    assert img is not None
    assert img.shape == (240, 400, 3)


def test_print_window_uses_render_full_content(fake_win):
    fake = fake_win()
    vision.capture_window_client(1)
    assert ("PrintWindow", 2) in fake.calls


def test_capture_rejects_zero_handle():
    assert vision.capture_window_client(0) is None


def test_capture_returns_none_when_window_rect_fails(fake_win):
    fake_win().rect_ok = False
    assert vision.capture_window_client(1) is None


def test_capture_returns_none_when_window_dc_fails(fake_win):
    fake_win().dc_ok = False
    assert vision.capture_window_client(1) is None


def test_capture_returns_none_for_blank_paint(fake_win):
    """PrintWindow 抓出纯黑 = 没画出来，必须当失败（否则黑图会误命中）。"""
    fake_win(pattern="black")
    assert vision.capture_window_client(1) is None


def test_capture_handles_zero_client_size(fake_win):
    fake_win(client=(0, 0, 0, 0))
    assert vision.capture_window_client(1) is None


def test_capture_result_is_writable_copy(fake_win):
    fake_win()
    img = vision.capture_window_client(1)
    img[0, 0] = (1, 2, 3)                 # 不能是只读视图，否则下游改图会炸
    assert np.array_equal(img[0, 0], np.array([1, 2, 3], np.uint8))
