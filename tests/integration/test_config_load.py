# -*- coding: utf-8 -*-
"""集成用例：配置文件损坏时必须"不崩、不丢、用默认值"。"""
from __future__ import annotations

import json

import pytest

from modules import config as cfg_module


BAD_SAMPLES = {
    "trailing_comma": '{"entry": {"threshold": 0.9,},}',
    "empty_file": "",
    "not_an_object": "[1, 2, 3]",
    "truncated": '{"entry": {"threshold": 0.9',
    "duplicate_brace": '{"a": 1}}',
}


def _write(path, text):
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("name,sample", BAD_SAMPLES.items())
def test_bad_json_falls_back_and_backs_up(tmp_config, name, sample):
    _write(tmp_config, sample)
    cfg = cfg_module.load()
    # 1) 不抛异常，且返回完整默认结构
    for key in cfg_module.DEFAULT_CONFIG:
        assert key in cfg
    # 2) 坏文件被留档，原位置已腾空（下次 save 会重建）
    backups = list(tmp_config.parent.glob(tmp_config.name + ".bad-*"))
    assert backups, f"{name} 没有生成 .bad 备份"


def test_missing_field_gets_default(tmp_config):
    _write(tmp_config, json.dumps({"entry": {"threshold": 0.9}}))
    cfg = cfg_module.load()
    assert cfg["entry"]["threshold"] == 0.9
    assert cfg["entry"]["check_interval"] == cfg_module.DEFAULT_CONFIG["entry"]["check_interval"]


def test_extra_field_is_kept(tmp_config):
    _write(tmp_config, json.dumps({"my_own_field": 123}))
    cfg = cfg_module.load()
    assert cfg["my_own_field"] == 123


def test_gbk_encoded_file_falls_back(tmp_config):
    tmp_config.write_bytes('{"entry": {"title": "游戏"}}'.encode("gbk"))
    cfg = cfg_module.load()
    assert "entry" in cfg
    assert list(tmp_config.parent.glob(tmp_config.name + ".bad-*"))


def test_bad_file_then_save_rebuilds_clean_config(tmp_config):
    _write(tmp_config, "{oops")
    cfg_module.load()
    cfg = cfg_module.load()          # 第二次：文件已被挪走，应该自动重建默认
    assert tmp_config.exists()
    cfg_module.save(cfg)
    assert json.loads(tmp_config.read_text(encoding="utf-8"))["entry"]["threshold"] == 0.85


def test_atomic_write_leaves_no_tmp_files(tmp_config):
    cfg = cfg_module.load()
    cfg_module.save(cfg)
    leftovers = list(tmp_config.parent.glob(".tmp-*.json"))
    assert leftovers == []


def test_atomic_write_keeps_bak_on_overwrite(tmp_config):
    cfg = cfg_module.load()
    cfg_module.save(cfg)
    cfg["entry"]["threshold"] = 0.91
    cfg_module.save(cfg)
    bak = tmp_config.with_name(tmp_config.name + ".bak")
    assert bak.exists()
    assert json.loads(bak.read_text(encoding="utf-8"))["entry"]["threshold"] == 0.85
