# -*- coding: utf-8 -*-
"""模板匹配与自动缩放（v1.6 的地基）。

合成图注意：底图必须有纹理。纯色底 + 纯色模板会让 TM_CCOEFF_NORMED 退化
（方差趋零，除数接近 0），分数完全随机 —— 这是踩过的坑，别再写成纯色。
"""
from __future__ import annotations

import json

import cv2
import numpy as np
import pytest

from modules import vision


def _scene(width=800, height=600, box=(300, 200, 500, 280)):
    """造一张带渐变背景 + 带纹理按钮的合成图，返回 (整图, 按钮局部图, 按钮左上角)。"""
    img = np.zeros((height, width, 3), np.uint8)
    for y in range(height):
        img[y, :, :] = (40 + y // 20) % 200
    x1, y1, x2, y2 = box
    cv2.rectangle(img, (x1, y1), (x2, y2), (0, 220, 255), -1)
    cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 0), 3)
    for i in range(5):
        cv2.line(img, (x1 + 10, y1 + 15 + i * 12), (x2 - 10, y1 + 15 + i * 12), (30, 30, 30), 2)
    return img, img[y1:y2, x1:x2].copy(), (x1, y1)


# ---------------------------------------------------------------------------
# find_best
# ---------------------------------------------------------------------------
def test_find_best_exact_match():
    scene, tpl, (x1, y1) = _scene()
    found = vision.find_best(scene, tpl, threshold=0.8, scales=(1.0,))
    assert found is not None
    cx, cy, w, h, score, scale = found
    assert score > 0.99
    assert (cx, cy) == (x1 + w // 2, y1 + h // 2)
    assert scale == 1.0


def test_find_best_scaled_match():
    scene, tpl, _ = _scene()
    small = cv2.resize(scene, (600, 450), interpolation=cv2.INTER_AREA)   # 0.75
    found = vision.find_best(small, tpl, threshold=0.8, scales=(0.75,))
    assert found is not None
    assert found[4] > 0.95
    assert found[5] == 0.75


def test_find_best_returns_none_for_empty_input():
    _, tpl, _ = _scene()
    assert vision.find_best(None, tpl) is None
    assert vision.find_best(np.zeros((10, 10, 3), np.uint8), None) is None


def test_find_best_skips_template_larger_than_screen():
    _, tpl, _ = _scene()
    tiny = np.zeros((50, 50, 3), np.uint8)
    assert vision.find_best(tiny, tpl, scales=(1.0,)) is None


def test_find_best_low_score_still_returned():
    """分数不够阈值也返回（方便日志看"差一点"），由调用方判断。"""
    scene, tpl, _ = _scene()
    noise = np.random.RandomState(0).randint(0, 255, tpl.shape, dtype=np.uint8)
    found = vision.find_best(scene, noise, threshold=0.99, scales=(1.0,))
    assert found is not None
    assert found[4] < 0.99


# ---------------------------------------------------------------------------
# 模板 meta 与 auto_scales
# ---------------------------------------------------------------------------
def test_template_meta_path(tmp_path):
    png = tmp_path / "btn.png"
    assert vision.template_meta_path(str(png)) == str(png) + ".meta.json"


def test_save_and_load_meta(tmp_path):
    png = tmp_path / "btn.png"
    assert vision.save_template_meta(str(png), 2560, 1600, 200, 80) is True
    meta = vision.load_template_meta(str(png))
    assert meta["client_w"] == 2560
    assert meta["client_h"] == 1600
    assert meta["tpl_w"] == 200


def test_load_meta_missing_returns_none(tmp_path):
    assert vision.load_template_meta(str(tmp_path / "nope.png")) is None


def test_auto_scales_no_meta_falls_back(tmp_path):
    png = tmp_path / "btn.png"
    assert vision.auto_scales(str(png), 1920) == (0.95, 1.0, 1.05)


def test_auto_scales_same_width_falls_back(tmp_path):
    png = tmp_path / "btn.png"
    vision.save_template_meta(str(png), 1920, 1080, 200, 80)
    assert vision.auto_scales(str(png), 1920) == (0.95, 1.0, 1.05)


def test_auto_scales_one_pixel_jitter_falls_back(tmp_path):
    png = tmp_path / "btn.png"
    vision.save_template_meta(str(png), 1920, 1080, 200, 80)
    assert vision.auto_scales(str(png), 1921) == (0.95, 1.0, 1.05)


def test_auto_scales_scales_around_base(tmp_path):
    png = tmp_path / "btn.png"
    vision.save_template_meta(str(png), 2560, 1600, 200, 80)
    assert vision.auto_scales(str(png), 1920) == (0.72, 0.75, 0.78)


def test_auto_scales_ignores_zero_client_width(tmp_path):
    png = tmp_path / "btn.png"
    vision.save_template_meta(str(png), 0, 0, 200, 80)
    assert vision.auto_scales(str(png), 1920) == (0.95, 1.0, 1.05)


def test_auto_scales_custom_fallback(tmp_path):
    png = tmp_path / "btn.png"
    assert vision.auto_scales(str(png), 1280, fallback=(0.9, 1.0, 1.1)) == (0.9, 1.0, 1.1)


def test_corrupted_meta_is_treated_as_missing(tmp_path):
    png = tmp_path / "btn.png"
    (tmp_path / "btn.png.meta.json").write_text("{bad json", encoding="utf-8")
    assert vision.load_template_meta(str(png)) is None
    assert vision.auto_scales(str(png), 1920) == (0.95, 1.0, 1.05)
