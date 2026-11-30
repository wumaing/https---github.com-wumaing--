# -*- coding: utf-8 -*-
"""
配置读写模块。

设计思路：
1. 代码里内置一份完整的默认配置（DEFAULT_CONFIG），保证"不改配置也能跑"；
2. 用户 config.json 只需要写想改的字段，加载时与默认配置做深度合并；
3. 后续做 UI 时，界面上的控件直接绑定 cfg 字典，保存时整个写回 config.json。
"""
from __future__ import annotations

import copy
import json
import logging
import os
import sys

from . import jsonio

logger = logging.getLogger(__name__)

# 项目根目录：
# - 源码运行时 = modules 的上一层；
# - 打包成 exe 后 __file__ 在临时解压目录里，必须改用 exe 自身所在目录，
#   否则配置文件和模板每次运行都会"消失"（写到临时目录去了）。
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

# ---------------------------------------------------------------------------
# 默认配置：每一项都带注释含义，UI 上的滑杆/表格对应的就是这里
# ---------------------------------------------------------------------------
DEFAULT_CONFIG = {
    "window": {
        # 游戏窗口标题关键字，填一部分即可（如 "原神"）；留空表示直接使用当前前台窗口
        "title_keyword": "",
        # auto = 自动判断窗口模式；也可强制 windowed / borderless / fullscreen
        "mode": "auto",
        # 是否每次操作前把游戏窗口切到前台
        "auto_activate": True,
        # 多久检查一次"游戏窗口是不是又失去焦点了"（秒）
        "activate_check_interval": 1.0,
    },
    "entry": {
        # 入口按钮模板：开局按钮 + 结算页"再来一次"按钮，命中任意一个就点击
        "templates": ["templates/start_btn.png", "templates/replay_btn.png"],
        # 模板匹配阈值，0.85 比较稳；误点就调高，识别不到就调低
        "threshold": 0.85,
        # 多尺度匹配：应对窗口缩放导致按钮尺寸变化
        "scales": [0.9, 1.0, 1.1],
        # 多久截一次图找入口按钮（秒）。太小费 CPU，太大反应慢
        "check_interval": 0.4,
        # 点击入口按钮后的冷却，防止连点（秒）
        "click_cooldown": 3.0,
        # 点击坐标随机偏移像素，避免永远点同一个点
        "click_jitter_px": 6,
        # 只在客户区的某个范围内找按钮，格式 [x1, y1, x2, y2]，null 表示全屏找
        "search_region": None,
    },
    # 技能表：键位、冷却秒数、优先级（数字越小越优先）、长按毫秒、是否启用
    "skills": [
        {"name": "技能1", "key": "1", "cooldown": 8.0, "priority": 1, "hold_ms": 60, "enabled": True},
        {"name": "技能2", "key": "2", "cooldown": 12.0, "priority": 2, "hold_ms": 60, "enabled": True},
    ],
    "timing": {
        # 主循环节拍（秒），50ms 足够灵敏
        "tick_interval": 0.05,
        # 冷却抖动比例：0.15 表示实际冷却 = 配置值 ×(1±15%)
        "cooldown_jitter": 0.15,
        # 两个技能之间的随机停顿范围（秒）
        "gap_min": 0.08,
        "gap_max": 0.20,
    },
    "safety": {
        # F9 启动/暂停，F10 紧急停止
        "toggle_key": "f9",
        "stop_key": "f10",
        # 鼠标甩到屏幕左上角自动停止（防失控）
        "corner_failsafe": True,
        # 最长连续运行分钟数，0 表示不限制（你要"一直跑到手动停"就保持 0）
        "max_session_minutes": 0,
    },
    # ------------------------------------------------------------------
    # 以下三块是 v1.2 新增：连点/连摁、宏录制、全局设置
    # ------------------------------------------------------------------
    "settings": {
        # 通用按压时长（毫秒）：点击、按键的默认按住时间
        "press_ms": 60,
        # 动作后的额外随机等待（毫秒），0 = 不加
        "jitter_ms": 0,
        # 点击坐标随机抖动（像素）
        "jitter_x": 6,
        "jitter_y": 6,
        # 瞬间定位：True 时"移动+按下"一次提交，全屏游戏必须开
        "instant_move": True,
        # 录制哪些事件（鼠标移动默认关，否则一秒几千条）
        "record_flags": {
            "keyboard": True,
            "mouse_click": True,
            "wheel": True,
            "mouse_move": False,
        },
        # 宏文件目录（相对项目根）
        "macro_dir": "macros",
        # 单个宏最多录多少步
        "max_steps": 5000,
        # 回放重复次数，0 = 一直重复到手动停
        "repeat": 0,
        # 每轮回放结束后等待（毫秒）
        "round_wait_ms": 0,
        # 回放速度倍率（0.06 ~ 15），只缩放间隔，不缩放按压时长
        "speed": 1.0,
        # 回放时目标窗口不在前台怎么办：pause / continue
        "on_window_lost": "pause",
        # 运行时隐藏主窗口（P2 用，先占位）
        "hide_on_run": False,
        # 关闭窗口时最小化到托盘（P2 用，先占位）
        "close_to_tray": False,
        # 开机自启（P2 用，先占位）
        "auto_start": False,
    },
    "hotkeys": {
        # 各功能的全局热键，填 keyboard 库支持的写法：f9 / ctrl+shift+q 等
        "clicker_toggle": "f9",
        "macro_record": "f10",
        "macro_play": "f11",
        "pause_resume": "f7",
        "emergency_stop": "f12",
    },
    "clicker": {
        "button": "left",           # left / right / middle
        "mode": "click",            # click / hold_click / press_hold（高级里改）
        # 只点，不移鼠标：位置永远取系统当前光标，玩家自己控制
        "interval_ms": 50,          # 两次按下的间隔（50 = 20 次/秒，10 = 100 次/秒）
        "press_ms": 5,              # 每次按下持续多久；太短（<2ms）部分游戏按帧采样会漏
        "hold_ms": 300,             # 连摁每次按住多久；长按不看这个值（长按=按住不放）
        "repeat": 0,                # 0 = 一直重复到手动停；N = 点 N 下自动停
        "max_seconds": 0,           # 0 = 不限；到点自动停
        "start_delay_ms": 0,
        "require_foreground": True, # 只在游戏窗口前台时连点，防误点桌面
    },
}


def _deep_merge(base: dict, override: dict) -> dict:
    """把 override 合并进 base 的副本；dict 递归合并，其它类型直接覆盖。"""
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _migrate(cfg: dict) -> dict:
    """把 v1.2/v1.3 的连点配置迁移到 v1.4（只点，不移鼠标）。"""
    ck = cfg.get("clicker")
    if isinstance(ck, dict) and ("pos_source" in ck or "double_click" in ck):
        for key in ("pos_source", "x", "y", "double_click", "jitter_x", "jitter_y", "jitter_ms"):
            ck.pop(key, None)
        ck["mode"] = "click"
        ck["button"] = "left"
        ck["interval_ms"] = 50
        ck["press_ms"] = 5
        ck.setdefault("require_foreground", True)
    return cfg


def _resolve_config_path(path: str | None = None) -> str:
    """
    决定这次读写哪个配置文件，优先级：显式参数 > 环境变量 GAMEAUTO_CONFIG > 默认路径。
    环境变量是给测试用的：让用例指向临时目录，绝不碰用户真实的 config.json。
    """
    if path:
        return path
    return os.environ.get("GAMEAUTO_CONFIG") or DEFAULT_CONFIG_PATH


def load(path: str | None = None) -> dict:
    """
    读取配置；文件不存在时用默认配置新建一份，方便用户直接改。

    容错：文件坏了（尾逗号、编码错、写到一半）不能崩，也不能丢数据——
    把坏文件改名成 config.json.bad-时间戳 留档，记一条 warning，本次用默认配置。
    """
    path = _resolve_config_path(path)
    if not os.path.exists(path):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        save(cfg, path)
        return cfg

    user_cfg, error = jsonio.read_json(path)
    if error is not None or not isinstance(user_cfg, dict):
        reason = error if error is not None else "顶层不是 JSON 对象"
        bad_path = jsonio.backup_bad_file(path)
        logger.warning("配置文件读取失败（%s）：%s；已备份为 %s，本次使用默认配置",
                       reason, path, bad_path or "（备份失败）")
        return copy.deepcopy(DEFAULT_CONFIG)
    return _migrate(_deep_merge(DEFAULT_CONFIG, user_cfg))


def save(cfg: dict, path: str | None = None) -> None:
    """写回配置文件（保留中文，缩进 2 空格）。原子写：不会留下半截 JSON。"""
    path = _resolve_config_path(path)
    jsonio.atomic_write_json(path, cfg, indent=2)


def resolve_path(p: str) -> str:
    """相对路径按项目根目录解析，绝对路径原样返回。"""
    if not p:
        return p
    return p if os.path.isabs(p) else os.path.join(BASE_DIR, p)
