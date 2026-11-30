# -*- coding: utf-8 -*-
"""视觉模块的纯函数：颜色解析、裁剪、帧差、找色。"""
from __future__ import annotations

import numpy as np
import pytest

from modules import vision


# ---------------------------------------------------------------------------
# parse_color：三种写法统一成 BGR
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value,expected", [
    ("#2fd6b0", (176, 214, 47)),
    ("2fd6b0", (176, 214, 47)),
    ("#2FD6B0", (176, 214, 47)),
    ("  #2fd6b0  ", (176, 214, 47)),
    ("47,214,176", (176, 214, 47)),
    ([47, 214, 176], (176, 214, 47)),
    ((47, 214, 176), (176, 214, 47)),
    ("#000000", (0, 0, 0)),
    ("#ffffff", (255, 255, 255)),
])
def test_parse_color_ok(value, expected):
    assert vision.parse_color(value) == expected


@pytest.mark.parametrize("value", [
    "", "   ", "#2fd6b", "#zzzzzz", "1,2", "1,2,3,4", None, 123, [], [1, 2],
])
def test_parse_color_invalid(value):
    assert vision.parse_color(value) is None


def test_parse_color_clamps_out_of_range():
    assert vision.parse_color("300,-5,999") == (255, 0, 255)


def test_parse_color_fullwidth_comma():
    assert vision.parse_color("47，214，176") == (176, 214, 47)


# ---------------------------------------------------------------------------
# crop_region
# ---------------------------------------------------------------------------
def test_crop_region_none_returns_same_image():
    img = np.zeros((50, 60, 3), np.uint8)
    out, ox, oy = vision.crop_region(img, None)
    assert out is img and ox == 0 and oy == 0


def test_crop_region_normal():
    img = np.zeros((100, 200, 3), np.uint8)
    out, ox, oy = vision.crop_region(img, [10, 20, 60, 80])
    assert out.shape[:2] == (60, 50)
    assert (ox, oy) == (10, 20)


def test_crop_region_clamps_out_of_bounds():
    img = np.zeros((100, 200, 3), np.uint8)
    out, ox, oy = vision.crop_region(img, [-50, -50, 9999, 9999])
    assert out.shape[:2] == (100, 200)
    assert (ox, oy) == (0, 0)


def test_crop_region_reversed_coords_still_valid():
    img = np.zeros((100, 200, 3), np.uint8)
    out, ox, oy = vision.crop_region(img, [80, 60, 20, 10])
    assert out.size > 0
    assert out.shape[0] >= 1 and out.shape[1] >= 1


# ---------------------------------------------------------------------------
# frame_diff
# ---------------------------------------------------------------------------
def test_frame_diff_none_is_max():
    img = np.zeros((10, 10, 3), np.uint8)
    assert vision.frame_diff(None, img) == 255.0
    assert vision.frame_diff(img, None) == 255.0


def test_frame_diff_shape_mismatch_is_max():
    a = np.zeros((10, 10, 3), np.uint8)
    b = np.zeros((12, 10, 3), np.uint8)
    assert vision.frame_diff(a, b) == 255.0


def test_frame_diff_identical_is_zero():
    a = np.full((10, 10, 3), 128, np.uint8)
    assert vision.frame_diff(a, a.copy()) == 0.0


def test_frame_diff_brightness_change():
    a = np.zeros((10, 10, 3), np.uint8)
    b = np.full((10, 10, 3), 100, np.uint8)
    assert vision.frame_diff(a, b) == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# find_color
# ---------------------------------------------------------------------------
def _image_with_red_block(size=100, block=10):
    img = np.zeros((size, size, 3), np.uint8)
    start = (size - block) // 2
    img[start:start + block, start:start + block] = (0, 0, 255)   # BGR 纯红
    return img


def test_find_color_ratio_below_threshold():
    img = _image_with_red_block()
    res = vision.find_color(img, ["#ff0000"], tolerance=0, mode="ratio", min_ratio=0.3)
    assert res["hit"] is False
    assert res["count"] == 100
    assert res["ratio"] == pytest.approx(0.01, abs=1e-4)


def test_find_color_ratio_above_threshold():
    img = _image_with_red_block()
    res = vision.find_color(img, ["#ff0000"], tolerance=0, mode="ratio", min_ratio=0.005)
    assert res["hit"] is True
    assert (res["cx"], res["cy"]) == (49, 49)


def test_find_color_exact_mode_hits_any_pixel():
    img = _image_with_red_block()
    res = vision.find_color(img, ["#ff0000"], tolerance=0, mode="exact")
    assert res["hit"] is True


def test_find_color_tolerance_boundary():
    img = np.full((10, 10, 3), (10, 10, 10), np.uint8)
    # 差 5，容差 5 应命中；容差 4 不命中
    assert vision.find_color(img, [(15, 15, 15)], tolerance=5, mode="exact")["hit"] is True
    assert vision.find_color(img, [(15, 15, 15)], tolerance=4, mode="exact")["hit"] is False


def test_find_color_empty_inputs():
    img = _image_with_red_block()
    assert vision.find_color(img, [])["hit"] is False
    assert vision.find_color(None, ["#ff0000"])["hit"] is False
    assert vision.find_color(np.zeros((0, 0, 3), np.uint8), ["#ff0000"])["hit"] is False


def test_find_color_ignores_bad_color_strings():
    img = _image_with_red_block()
    res = vision.find_color(img, ["not-a-color"], mode="exact")
    assert res["hit"] is False
    assert res["colors"] == []
