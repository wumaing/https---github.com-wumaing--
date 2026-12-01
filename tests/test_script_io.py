# -*- coding: utf-8 -*-
"""I-2：load_script 异常/边界契约 + S-1 附带的脚本结构白名单。

契约：读取失败返回 None 并记 warning（app.py 靠 if not data 兜底）；
合法 JSON 但结构非法（顶层 list、steps 是字符串……）同样拒载，
否则 UI 的 len(steps) / steps[i].get 会直接崩。
"""
from __future__ import annotations

import json
import logging

import pytest

from modules import script as script_module


def test_load_missing_file_returns_none(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger=script_module.logger.name):
        assert script_module.load_script(str(tmp_path / "nope.json")) is None
    assert any("读取失败" in rec.getMessage() for rec in caplog.records)


def test_load_bad_json_returns_none_with_warning(tmp_path, caplog):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=script_module.logger.name):
        assert script_module.load_script(str(path)) is None
    assert any("读取失败" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize("payload", [
    "[1, 2, 3]",            # 顶层 list
    '"hello"',              # 顶层字符串
    "123",                  # 顶层数字
    "null",
])
def test_load_non_object_top_level_rejected(tmp_path, payload, caplog):
    path = tmp_path / "s.json"
    path.write_text(payload, encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=script_module.logger.name):
        assert script_module.load_script(str(path)) is None
    assert any("结构非法" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize("data", [
    {"version": 1, "name": "t", "steps": "not-a-list"},
    {"version": 1, "name": "t", "steps": {"0": {}}},
    {"version": 1, "name": "t", "steps": [{"type": "wait"}, "oops"]},
    {"version": "1", "name": "t", "steps": []},      # version 必须是 int
    {"version": 1, "name": 42, "steps": []},         # name 必须是 str
])
def test_load_invalid_structure_rejected(tmp_path, data, caplog):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=script_module.logger.name):
        assert script_module.load_script(str(path)) is None
    assert any("结构非法" in rec.getMessage() for rec in caplog.records)


def test_load_valid_script_roundtrip(tmp_path):
    data = {"version": 1, "name": "合法脚本", "window": "Game",
            "loop": {"mode": "count", "count": 2, "interval_ms": 100},
            "steps": [{"id": 1, "type": "wait", "ms": 10}]}
    path = tmp_path / "ok.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    loaded = script_module.load_script(str(path))
    assert loaded == data, "合法脚本必须原样读回（向后兼容）"


def test_load_legacy_script_without_optional_fields(tmp_path):
    """老脚本可能没 version/name/loop，照样要能读。"""
    data = {"steps": [{"type": "wait", "ms": 5}]}
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert script_module.load_script(str(path)) == data


def test_load_empty_steps_is_valid(tmp_path):
    data = {"version": 1, "name": "空脚本", "steps": []}
    path = tmp_path / "empty.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert script_module.load_script(str(path)) == data
