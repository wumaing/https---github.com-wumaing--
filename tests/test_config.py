# -*- coding: utf-8 -*-
"""配置模块：合并、迁移、读写容错。"""
from __future__ import annotations

import copy
import json

import pytest

from modules import config as cfg_module


# ---------------------------------------------------------------------------
# _deep_merge
# ---------------------------------------------------------------------------
def test_deep_merge_nested():
    base = {"a": {"x": 1, "y": 2}, "b": 3}
    override = {"a": {"y": 20, "z": 30}}
    merged = cfg_module._deep_merge(base, override)
    assert merged == {"a": {"x": 1, "y": 20, "z": 30}, "b": 3}


@pytest.mark.parametrize("override,expected", [
    ({"b": 99}, 99),
    ({"b": None}, None),
    ({"b": "text"}, "text"),
    ({"b": [1, 2]}, [1, 2]),
])
def test_deep_merge_scalar_override(override, expected):
    merged = cfg_module._deep_merge({"b": 3}, override)
    assert merged["b"] == expected


def test_deep_merge_does_not_mutate_base():
    base = {"a": {"x": 1}}
    cfg_module._deep_merge(base, {"a": {"x": 2}})
    assert base == {"a": {"x": 1}}


def test_deep_merge_result_is_independent():
    base = {"a": {"x": 1}}
    merged = cfg_module._deep_merge(base, {})
    merged["a"]["x"] = 999
    assert base["a"]["x"] == 1


def test_deep_merge_empty_override():
    base = {"a": 1}
    assert cfg_module._deep_merge(base, None) == base


# ---------------------------------------------------------------------------
# _migrate
# ---------------------------------------------------------------------------
def test_migrate_removes_legacy_clicker_keys():
    cfg = {"clicker": {"pos_source": "cursor", "x": 10, "y": 20, "double_click": True,
                       "jitter_x": 3, "jitter_y": 3, "jitter_ms": 50}}
    out = cfg_module._migrate(cfg)
    for key in ("pos_source", "x", "y", "double_click", "jitter_x", "jitter_y", "jitter_ms"):
        assert key not in out["clicker"]
    assert out["clicker"]["mode"] == "click"
    assert out["clicker"]["button"] == "left"
    assert out["clicker"]["require_foreground"] is True


def test_migrate_leaves_new_config_alone():
    cfg = {"clicker": {"mode": "press_hold", "button": "right", "interval_ms": 20}}
    out = cfg_module._migrate(copy.deepcopy(cfg))
    assert out == cfg


def test_migrate_tolerates_non_dict_clicker():
    cfg = {"clicker": "broken"}
    assert cfg_module._migrate(cfg) == {"clicker": "broken"}


# ---------------------------------------------------------------------------
# load / save / _resolve_config_path
# ---------------------------------------------------------------------------
def test_load_creates_default_when_missing(tmp_config):
    assert not tmp_config.exists()
    cfg = cfg_module.load()
    assert tmp_config.exists()
    assert set(cfg_module.DEFAULT_CONFIG).issubset(cfg.keys())


def test_load_save_roundtrip(tmp_config):
    cfg = cfg_module.load()
    cfg["entry"]["threshold"] = 0.93
    cfg_module.save(cfg)
    again = cfg_module.load()
    assert again["entry"]["threshold"] == 0.93


def test_load_uses_env_var(tmp_config, tmp_path):
    """GAMEAUTO_CONFIG 生效时，显式路径优先级最高。"""
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"entry": {"threshold": 0.77}}), encoding="utf-8")
    cfg = cfg_module.load(str(other))
    assert cfg["entry"]["threshold"] == 0.77
    # 环境变量那份没被碰过
    assert not tmp_config.exists()


def test_resolve_path_prefers_argument(tmp_config, tmp_path):
    explicit = str(tmp_path / "x.json")
    assert cfg_module._resolve_config_path(explicit) == explicit


def test_resolve_path_falls_back_to_default(monkeypatch):
    monkeypatch.delenv("GAMEAUTO_CONFIG", raising=False)
    assert cfg_module._resolve_config_path() == cfg_module.DEFAULT_CONFIG_PATH


def test_save_keeps_utf8_readable(tmp_config):
    cfg = cfg_module.load()
    cfg_module.save(cfg)
    text = tmp_config.read_text(encoding="utf-8")
    assert "技能1" in text        # 中文没有被转成 \uXXXX


def test_all_default_keys_present_after_load(tmp_config):
    cfg = cfg_module.load()
    for section, value in cfg_module.DEFAULT_CONFIG.items():
        assert section in cfg
        if isinstance(value, dict):
            assert isinstance(cfg[section], dict)
