# -*- coding: utf-8 -*-
"""I-3：jsonio 三函数直接单测。

atomic_write_json / read_json / backup_bad_file 是 config/macro/script 共用的落盘底层，
"数据不丢"这条链路必须有直接契约，不能只靠 config 集成间接覆盖。
"""
from __future__ import annotations

import json
import os
import time

import pytest

from modules import jsonio


# ----------------------------------------------------------------------
# atomic_write_json
# ----------------------------------------------------------------------
def test_atomic_write_roundtrip_and_no_tmp_left(tmp_path):
    path = tmp_path / "a.json"
    jsonio.atomic_write_json(str(path), {"键": "值"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"键": "值"}
    assert list(tmp_path.glob(".tmp-*")) == []


def test_atomic_write_keeps_bak_by_default(tmp_path):
    path = tmp_path / "a.json"
    path.write_text('{"old": 1}', encoding="utf-8")
    jsonio.atomic_write_json(str(path), {"new": 2})
    assert json.loads((tmp_path / "a.json.bak").read_text(encoding="utf-8")) == {"old": 1}
    assert json.loads(path.read_text(encoding="utf-8")) == {"new": 2}


def test_atomic_write_keep_bak_false_no_bak(tmp_path):
    path = tmp_path / "a.json"
    path.write_text('{"old": 1}', encoding="utf-8")
    jsonio.atomic_write_json(str(path), {"new": 2}, keep_bak=False)
    assert not (tmp_path / "a.json.bak").exists()


def test_atomic_write_ensure_parent_creates_dirs(tmp_path):
    path = tmp_path / "deep" / "nested" / "a.json"
    jsonio.atomic_write_json(str(path), {"ok": True})
    assert path.exists()


def test_atomic_write_failure_reraises_and_cleans_tmp(tmp_path, monkeypatch):
    path = tmp_path / "a.json"
    monkeypatch.setattr(jsonio.os, "replace",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        jsonio.atomic_write_json(str(path), {"x": 1})
    assert list(tmp_path.glob(".tmp-*")) == [], "失败的临时文件必须清掉"


# ----------------------------------------------------------------------
# read_json
# ----------------------------------------------------------------------
def test_read_json_success(tmp_path):
    path = tmp_path / "a.json"
    path.write_text('{"a": [1, 2]}', encoding="utf-8")
    data, error = jsonio.read_json(str(path))
    assert error is None and data == {"a": [1, 2]}


def test_read_json_missing_file(tmp_path):
    data, error = jsonio.read_json(str(tmp_path / "nope.json"))
    assert data is None and isinstance(error, OSError)


def test_read_json_bad_json(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{bad", encoding="utf-8")
    data, error = jsonio.read_json(str(path))
    assert data is None and isinstance(error, ValueError)


def test_read_json_directory_returns_oserror(tmp_path):
    data, error = jsonio.read_json(str(tmp_path))
    assert data is None and isinstance(error, OSError)


def test_read_json_bad_encoding(tmp_path):
    path = tmp_path / "bad.json"
    path.write_bytes(b"\xff\xfe{}")          # 非法 UTF-8
    data, error = jsonio.read_json(str(path))
    assert data is None and error is not None


# ----------------------------------------------------------------------
# backup_bad_file
# ----------------------------------------------------------------------
def test_backup_bad_file_renames_and_preserves_bytes(tmp_path):
    path = tmp_path / "a.json"
    original = b'{"broken": \xff\xfe'         # 坏字节必须原样留下
    path.write_bytes(original)
    target = jsonio.backup_bad_file(str(path))
    assert target and os.path.exists(target)
    assert ".bad-" in target
    assert not path.exists(), "原文件已被改名移走"
    with open(target, "rb") as fh:
        assert fh.read() == original, "备份内容必须等于原始坏字节"


def test_backup_bad_file_timestamp_conflict_gets_suffix(tmp_path, monkeypatch):
    monkeypatch.setattr(jsonio.time, "strftime", lambda fmt: "20261201-120000")
    path = tmp_path / "a.json"
    path.write_text("{bad1", encoding="utf-8")
    first = jsonio.backup_bad_file(str(path))
    assert first.endswith(".bad-20261201-120000")

    path.write_text("{bad2", encoding="utf-8")
    second = jsonio.backup_bad_file(str(path))
    assert second.endswith(".bad-20261201-120000-1"), "同名冲突要加 -1 后缀"

    path.write_text("{bad3", encoding="utf-8")
    third = jsonio.backup_bad_file(str(path))
    assert third.endswith(".bad-20261201-120000-2")
    # 三份备份内容各自独立
    assert open(first, encoding="utf-8").read() == "{bad1"
    assert open(second, encoding="utf-8").read() == "{bad2"
    assert open(third, encoding="utf-8").read() == "{bad3"


def test_backup_bad_file_failure_returns_empty(tmp_path, monkeypatch):
    path = tmp_path / "a.json"
    path.write_text("{bad", encoding="utf-8")
    monkeypatch.setattr(jsonio.os, "replace",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("locked")))
    assert jsonio.backup_bad_file(str(path)) == ""
    assert path.exists(), "备份失败时原文件不许动"


def test_backup_bad_file_missing_returns_empty(tmp_path):
    assert jsonio.backup_bad_file(str(tmp_path / "nope.json")) == ""
