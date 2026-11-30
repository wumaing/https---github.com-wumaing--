# -*- coding: utf-8 -*-
"""图片读写、模板缓存、抓屏器：这些是"胶水层"，用假对象钉住行为。"""
from __future__ import annotations

import sys
import types

import cv2
import numpy as np
import pytest

from modules import vision


def _make_png(path, color=(0, 0, 255)):
    img = np.zeros((20, 30, 3), np.uint8)
    img[:, :] = color
    assert vision.imwrite_unicode(str(path), img)


# ---------------------------------------------------------------------------
# imread / imwrite：中文路径
# ---------------------------------------------------------------------------
def test_imwrite_and_imread_unicode_path(tmp_path):
    p = tmp_path / "中文 目录" / "按钮 图.png"
    _make_png(p)
    img = vision.imread_unicode(str(p))
    assert img is not None and img.shape == (20, 30, 3)


def test_imread_missing_returns_none(tmp_path):
    assert vision.imread_unicode(str(tmp_path / "nope.png")) is None


def test_imread_empty_file_returns_none(tmp_path):
    p = tmp_path / "empty.png"
    p.write_bytes(b"")
    assert vision.imread_unicode(str(p)) is None


def test_imwrite_bad_extension_returns_false(tmp_path):
    img = np.zeros((5, 5, 3), np.uint8)
    assert vision.imwrite_unicode(str(tmp_path / "a.zzz"), img) is False


# ---------------------------------------------------------------------------
# TemplateCache
# ---------------------------------------------------------------------------
def test_template_cache_miss_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(vision.cfg_module, "resolve_path", lambda p: p)
    assert vision.TemplateCache().get(str(tmp_path / "nope.png")) is None


def test_template_cache_reads_once_then_hits(tmp_path, monkeypatch):
    monkeypatch.setattr(vision.cfg_module, "resolve_path", lambda p: p)
    p = tmp_path / "btn.png"
    _make_png(p)

    calls = []
    real = vision.imread_unicode
    monkeypatch.setattr(vision, "imread_unicode",
                        lambda path: calls.append(path) or real(path))

    cache = vision.TemplateCache()
    first = cache.get(str(p))
    second = cache.get(str(p))
    assert first is not None and second is not None
    assert first is second
    assert len(calls) == 1          # 第二次走缓存，没再读盘


def test_template_cache_reloads_when_mtime_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(vision.cfg_module, "resolve_path", lambda p: p)
    p = tmp_path / "btn.png"
    _make_png(p, (0, 0, 255))

    calls = []
    real = vision.imread_unicode
    monkeypatch.setattr(vision, "imread_unicode",
                        lambda path: calls.append(path) or real(path))

    cache = vision.TemplateCache()
    cache.get(str(p))
    import os
    os.utime(str(p), (1, 1))        # 模拟替换了模板图
    cache.get(str(p))
    assert len(calls) == 2


def test_template_cache_returns_none_after_file_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(vision.cfg_module, "resolve_path", lambda p: p)
    p = tmp_path / "btn.png"
    _make_png(p)
    cache = vision.TemplateCache()
    assert cache.get(str(p)) is not None
    p.unlink()
    assert cache.get(str(p)) is None


# ---------------------------------------------------------------------------
# ScreenGrabber：用假 mss 模块
# ---------------------------------------------------------------------------
class _FakeSct:
    def __init__(self):
        self.monitors = [{}, {"left": 0, "top": 0, "width": 1920, "height": 1080}]
        self.grabbed = []
        self.closed = False

    def grab(self, region):
        self.grabbed.append(dict(region))
        h = region["height"]
        w = region["width"]
        frame = np.zeros((h, w, 4), np.uint8)
        frame[:, :, 3] = 255
        return frame

    def close(self):
        self.closed = True


@pytest.fixture
def fake_mss(monkeypatch):
    sct = _FakeSct()
    mod = types.SimpleNamespace(mss=lambda: sct)
    monkeypatch.setitem(sys.modules, "mss", mod)
    return sct


def test_grabber_primary_monitor(fake_mss):
    g = vision.ScreenGrabber()
    img = g.grab()
    assert img.shape == (1080, 1920, 3)
    assert fake_mss.grabbed[0] == {"left": 0, "top": 0, "width": 1920, "height": 1080}


def test_grabber_region(fake_mss):
    g = vision.ScreenGrabber()
    img = g.grab((10, 20, 40, 60))          # left, top, right, bottom
    assert img.shape == (40, 30, 3)
    assert fake_mss.grabbed[0] == {"left": 10, "top": 20, "width": 30, "height": 40}


def test_grabber_degenerate_region_is_clamped(fake_mss):
    g = vision.ScreenGrabber()
    img = g.grab((10, 20, 10, 20))          # 宽高为 0
    assert img.shape == (1, 1, 3)


def test_capture_window_client_rejects_bad_handle():
    assert vision.capture_window_client(0) is None
    assert vision.capture_window_client(0x7FFFFFF0) is None


def test_grabber_close_releases(fake_mss):
    g = vision.ScreenGrabber()
    g.grab()
    g.close()
    assert fake_mss.closed is True
    g.close()                       # 重复 close 不应抛
