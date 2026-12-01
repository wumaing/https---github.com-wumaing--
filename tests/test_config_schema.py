# -*- coding: utf-8 -*-
"""I-5：配置 schema 校验 + 窗口标题脱敏（S-5）。

schema 是"只警告不拒绝"：老配置超界也要能跑，但必须在日志里点出来。
DEFAULT_CONFIG 本身必须永远通过 schema（否则 schema 和默认值脱节）。
"""
from __future__ import annotations

import copy
import logging

import pytest

from modules import config as cfg_module
from modules import window as window_module


# ----------------------------------------------------------------------
# schema 本体
# ----------------------------------------------------------------------
def test_default_config_passes_schema():
    assert cfg_module.validate_config(copy.deepcopy(cfg_module.DEFAULT_CONFIG)) == []


@pytest.mark.parametrize("patch,expect_fragment", [
    ({"entry": {"threshold": "high"}}, "threshold"),
    ({"entry": {"threshold": 1.5}}, "threshold"),
    ({"window": {"mode": "weird"}}, "mode"),
    ({"clicker": {"button": "fourth"}}, "button"),
    ({"settings": {"on_window_lost": "explode"}}, "on_window_lost"),
    ({"skills": [{"key": "e", "cooldown": "fast"}]}, "cooldown"),
    ({"entry": {"search_region": [1, 2, 3]}}, "search_region"),
])
def test_invalid_values_are_reported(patch, expect_fragment):
    errors = cfg_module.validate_config(patch)
    assert errors, f"{patch} 应该被 schema 拦下"
    assert any(expect_fragment in e for e in errors)


def test_partial_config_is_valid():
    """用户配置只需要写想改的字段（深度合并前校验），部分配置不算错。"""
    assert cfg_module.validate_config({"entry": {"threshold": 0.9}}) == []


def test_unknown_keys_allowed_for_forward_compat():
    """新版本的键在老 schema 下不该报错（additionalProperties=true）。"""
    assert cfg_module.validate_config({"future_section": {"x": 1}}) == []


def test_load_warns_on_invalid_config(tmp_config, caplog):
    tmp_config.write_text('{"entry": {"threshold": "high"}}', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=cfg_module.logger.name):
        cfg = cfg_module.load()
    # 只警告不拒绝：配置仍按默认兜底合并，程序照跑
    assert cfg["entry"]["threshold"] == "high" or cfg["entry"]["threshold"] == 0.85
    assert any("校验未通过" in rec.getMessage() for rec in caplog.records)


def test_load_valid_config_no_warning(tmp_config, caplog):
    tmp_config.write_text('{"entry": {"threshold": 0.91}}', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=cfg_module.logger.name):
        cfg = cfg_module.load()
    assert cfg["entry"]["threshold"] == 0.91
    assert not any("校验未通过" in rec.getMessage() for rec in caplog.records)


# ----------------------------------------------------------------------
# 窗口标题脱敏（S-5）
# ----------------------------------------------------------------------
def test_mask_title_hides_full_text():
    secret = "张三的私密文档 - 记事本"
    masked = window_module.mask_title(secret)
    assert secret not in masked
    assert "私密" not in masked and "记事本" not in masked
    assert masked.startswith("张三")           # 只留前 2 字
    assert "#" in masked                      # 带哈希便于区分窗口


def test_mask_title_stable_hash():
    a = window_module.mask_title("同一个窗口标题")
    b = window_module.mask_title("同一个窗口标题")
    assert a == b, "同一标题的脱敏结果必须稳定（日志里要能关联）"


def test_mask_title_different_titles_differ():
    assert window_module.mask_title("窗口A") != window_module.mask_title("窗口B")


def test_mask_title_empty_and_short():
    assert window_module.mask_title("") == ""
    assert window_module.mask_title(None) == ""
    assert "AB" in window_module.mask_title("AB")


def test_engine_log_lines_use_masked_title():
    """钉住 engine/macro 的落盘日志：标题必须过 mask_title，不许原文进日志。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    engine = (root / "modules" / "engine.py").read_text(encoding="utf-8")
    macro = (root / "modules" / "macro.py").read_text(encoding="utf-8")
    assert "window.mask_title(fg)" in engine
    assert "window.mask_title(title)" in engine
    assert "window.mask_title(title)" in macro
