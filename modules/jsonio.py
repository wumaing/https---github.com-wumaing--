# -*- coding: utf-8 -*-
"""
JSON 落盘的小工具：原子写 + 坏文件备份。

为什么需要它：
    以前 config / 宏 / 脚本都是 open(path, "w") 直接覆盖。写到一半被关进程或者断电，
    磁盘上就留下半截 JSON；下次启动 load 又 except 吞掉，用户看到的是"我的宏凭空消失了"。

做法：
    先写同目录的临时文件 → fsync → 必要时把旧文件复制成 .bak → os.replace 原子替换。
    os.replace 在同一分区内是原子的，所以磁盘上要么是旧文件、要么是新文件，不会出现半截。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time


def ensure_parent(path: str) -> None:
    """确保目标文件的父目录存在（path 只有文件名时不动）。"""
    folder = os.path.dirname(os.path.abspath(path))
    if folder:
        os.makedirs(folder, exist_ok=True)


def atomic_write_json(path: str, data, *, indent: int = 2, keep_bak: bool = True) -> None:
    """把 data 以 JSON 原子写入 path；旧文件默认留一份 .bak。"""
    ensure_parent(path)
    folder = os.path.dirname(os.path.abspath(path))
    # 临时文件必须和目标同目录，否则 os.replace 可能跨分区失败
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=indent)
            handle.flush()
            os.fsync(handle.fileno())
        if keep_bak and os.path.exists(path):
            try:
                shutil.copy2(path, path + ".bak")
            except OSError:
                pass          # 备份失败不该阻断主流程
        os.replace(tmp_path, path)
    except BaseException:
        # 失败就把临时文件清掉，别留一地垃圾
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def backup_bad_file(path: str) -> str:
    """
    把读不动的文件改名成 xxx.bad-YYYYmmdd-HHMMSS，返回新路径（失败返回空串）。
    目的：既不丢用户数据，又让下次启动能干净地重建一份。
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = f"{path}.bad-{stamp}"
    index = 1
    while os.path.exists(target):
        target = f"{path}.bad-{stamp}-{index}"
        index += 1
    try:
        os.replace(path, target)
        return target
    except OSError:
        return ""


def read_json(path: str):
    """
    读 JSON，返回 (数据, 异常)。异常为 None 表示成功。
    调用方自己决定是抛、是回退默认值、还是记日志——这里不做策略。
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle), None
    except (OSError, ValueError, UnicodeError) as exc:
        return None, exc
