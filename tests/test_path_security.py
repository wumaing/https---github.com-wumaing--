# -*- coding: utf-8 -*-
"""S-4 安全闭环：相对路径不许越出项目根（`../` 穿越），越界模板拒绝读盘。

resolve_path / script_dir / macro_dir / TemplateCache / app._abs_template 共用
config.safe_join 这一道闸；绝对路径（UI 显式导入导出）不属于穿越面，原样放行。
"""
from __future__ import annotations

import os

import pytest

from modules import config as cfg_module, macro as macro_module
from modules import script as script_module, vision


# ----------------------------------------------------------------------
# safe_join / resolve_path 本体
# ----------------------------------------------------------------------
@pytest.mark.parametrize("rel", [
    "../outside.png",
    "..\\outside.png",
    "templates/../../etc/passwd",
    "a/../../b",
])
def test_safe_join_rejects_escape(rel):
    with pytest.raises(ValueError):
        cfg_module.safe_join(cfg_module.BASE_DIR, rel)


@pytest.mark.parametrize("rel", [
    "templates/a.png",
    "templates/子目录/b.png",
    "./templates/a.png",
    "a/../b.png",            # 规范化后仍在根内，合法
])
def test_safe_join_allows_inside(rel):
    resolved = cfg_module.safe_join(cfg_module.BASE_DIR, rel)
    assert os.path.commonpath([os.path.realpath(cfg_module.BASE_DIR), resolved]) \
        == os.path.realpath(cfg_module.BASE_DIR)


def test_resolve_path_rejects_traversal():
    with pytest.raises(ValueError):
        cfg_module.resolve_path("../secret.txt")


def test_resolve_path_absolute_passthrough():
    assert cfg_module.resolve_path("D:\\elsewhere\\a.png") == "D:\\elsewhere\\a.png"


def test_resolve_path_empty_passthrough():
    assert cfg_module.resolve_path("") == ""


# ----------------------------------------------------------------------
# 消费端：模板缓存越界拒绝读盘
# ----------------------------------------------------------------------
def test_template_cache_rejects_traversal(caplog):
    # 直接构造穿越路径：哪怕项目外真有同名文件，也不许读进内存
    cache = vision.TemplateCache()
    with caplog.at_level("WARNING", logger=vision.logger.name):
        assert cache.get("../outside_secret.png") is None
        assert cache.get("templates/../../outside_secret.png") is None
    assert any("越界" in rec.getMessage() for rec in caplog.records)


def test_script_dir_traversal_falls_back(tmp_config, monkeypatch, caplog):
    monkeypatch.setattr(cfg_module, "load",
                        lambda: {"settings": {"script_dir": "../evil_scripts"}})
    with caplog.at_level("WARNING", logger=script_module.logger.name):
        path = script_module.script_dir()
    assert os.path.realpath(path) == os.path.realpath(os.path.join(cfg_module.BASE_DIR, "scripts"))
    assert any("越界" in rec.getMessage() for rec in caplog.records)


def test_macro_dir_traversal_falls_back(monkeypatch):
    monkeypatch.setattr(macro_module.cfg_module, "load",
                        lambda: {"settings": {"macro_dir": "../evil_macros"}})
    path = macro_module.macro_dir()
    assert os.path.realpath(path) == os.path.realpath(os.path.join(cfg_module.BASE_DIR, "macros"))


def test_app_abs_template_returns_empty_on_traversal():
    app_path = os.path.join(cfg_module.BASE_DIR, "app.py")
    if not os.path.exists(app_path):       # pragma: no cover
        pytest.skip("app.py 不在预期位置")
    import importlib.util
    spec = importlib.util.spec_from_file_location("_app_under_test", app_path)
    if spec is None:                       # pragma: no cover
        pytest.skip("无法加载 app.py")
    # 不真正 import 整个 Tk 应用，只验证 _abs_template 的源码已走 resolve_path 防线
    source = open(app_path, encoding="utf-8").read()
    assert "def _abs_template" in source
    body = source.split("def _abs_template", 1)[1].split("\ndef ", 1)[0]
    assert "resolve_path" in body and "ValueError" in body
