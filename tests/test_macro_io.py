# -*- coding: utf-8 -*-
"""I-1：list_macros 接口契约。

app.py 的宏列表用 item["path"] / item["steps"] / item["duration_ms"] 直接下标消费，
字段改名/删字段就是 UI 当场 KeyError，CI 必须拦得住。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from modules import macro as macro_module

REQUIRED_KEYS = {"path", "file", "name", "steps", "duration_ms", "created_at", "data"}


@pytest.fixture
def macro_folder(tmp_path, monkeypatch) -> Path:
    folder = tmp_path / "macros"
    folder.mkdir()
    monkeypatch.setattr(macro_module, "macro_dir", lambda: str(folder))
    return folder


def _write_macro(folder: Path, filename: str, name: str, created_at: str,
                 events: list | None = None):
    data = {
        "schema": 2, "version": 1, "name": name, "created_at": created_at,
        "coord_space": "client",
        "window": {"title": "Game", "client_w": 1920, "client_h": 1080},
        "events": events if events is not None else [
            {"t": 0, "type": "key_down", "scan": 30},
            {"t": 1500, "type": "key_up", "scan": 30},
        ],
    }
    (folder / filename).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def test_list_macros_returns_full_contract(macro_folder):
    raw = _write_macro(macro_folder, "a.json", "宏A", "2026-12-01T10:00:00+08:00")
    items = macro_module.list_macros()
    assert len(items) == 1
    item = items[0]
    assert REQUIRED_KEYS.issubset(item.keys()), "UI 直接下标消费的字段一个都不能少"
    assert isinstance(item["steps"], int) and item["steps"] == 2
    assert isinstance(item["duration_ms"], (int, float)) and item["duration_ms"] == 1500
    assert item["name"] == "宏A"
    assert item["file"] == "a.json"
    assert os.path.isfile(item["path"])
    assert item["data"] == raw


def test_list_macros_sorted_by_created_at_desc(macro_folder):
    _write_macro(macro_folder, "old.json", "旧", "2026-01-01T00:00:00+08:00")
    _write_macro(macro_folder, "new.json", "新", "2026-12-01T00:00:00+08:00")
    _write_macro(macro_folder, "mid.json", "中", "2026-06-01T00:00:00+08:00")
    names = [item["name"] for item in macro_module.list_macros()]
    assert names == ["新", "中", "旧"]


def test_list_macros_skips_non_json(macro_folder):
    _write_macro(macro_folder, "a.json", "宏A", "2026-12-01T00:00:00+08:00")
    (macro_folder / "note.txt").write_text("不是宏", encoding="utf-8")
    (macro_folder / "b.json.bak").write_text("{}", encoding="utf-8")
    (macro_folder / "sub").mkdir()
    assert [item["file"] for item in macro_module.list_macros()] == ["a.json"]


def test_list_macros_skips_corrupt_json(macro_folder):
    _write_macro(macro_folder, "good.json", "好", "2026-12-01T00:00:00+08:00")
    (macro_folder / "bad.json").write_text("{not json", encoding="utf-8")
    (macro_folder / "list.json").write_text("[1,2,3]", encoding="utf-8")  # 顶层非对象
    items = macro_module.list_macros()
    assert [item["file"] for item in items if item["file"] == "good.json"] == ["good.json"]
    assert all(item["file"] != "bad.json" for item in items)
    assert all(item["file"] != "list.json" for item in items)


def test_list_macros_empty_events_duration_zero(macro_folder):
    _write_macro(macro_folder, "empty.json", "空宏", "2026-12-01T00:00:00+08:00", events=[])
    item = next(i for i in macro_module.list_macros() if i["file"] == "empty.json")
    assert item["steps"] == 0
    assert item["duration_ms"] == 0          # UI 里 duration_ms/1000 不能崩


def test_list_macros_falls_back_to_filename(macro_folder):
    data = {"events": []}                    # 没 name、没 created_at 的老文件也要能列
    (macro_folder / "legacy.json").write_text(json.dumps(data), encoding="utf-8")
    item = next(i for i in macro_module.list_macros() if i["file"] == "legacy.json")
    assert item["name"] == "legacy"
    assert item["created_at"] == ""


# ----------------------------------------------------------------------
# 源码护栏：钉住 UI 消费端的下标访问，字段改名时双向报警
# ----------------------------------------------------------------------
def test_app_consumes_list_macros_contract_keys():
    app = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
    assert 'item["path"]' in app or "item['path']" in app
    assert 'item["steps"]' in app or "item['steps']" in app
    assert 'item["duration_ms"]' in app or "item['duration_ms']" in app
    assert "macro_module.list_macros()" in app
