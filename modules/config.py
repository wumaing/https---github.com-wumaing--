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
        # 回放时目标窗口不在前台怎么办：pause（默认，原地等） / continue（照打）
        "on_window_lost": "pause",
        # 界面轮询间隔（毫秒）：越大越省 CPU、界面越顺滑，但状态/统计刷新会稍慢
        "poll_interval_ms": 200,
        # 点右上角 × 的行为：exit = 真正退出并停止所有任务；minimize = 最小化到任务栏，后台继续运行
        "close_action": "exit",
    },
    "hotkeys": {
        # 各功能的全局热键，填 keyboard 库支持的写法：f9 / ctrl+shift+q 等
        "clicker_toggle": "f9",
        # 图色脚本的快捷启停：按一下开始跑，再按一下停（不用切回界面）
        "script_toggle": "f8",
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


# ---------------------------------------------------------------------------
# 结构校验（I-5）：load 之后用机器可读 schema 校验用户配置的类型/枚举/范围。
# 只警告、不拒绝：老配置即使超界也必须能继续跑，校验是为了把"配错了"
# 在日志里点出来，而不是把用户挡在门外。DEFAULT_CONFIG 在模块导入时硬校验。
# ---------------------------------------------------------------------------
_SCHEMA_CACHE = None


def _load_schema() -> dict | None:
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_schema.json")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                _SCHEMA_CACHE = json.load(fh)
        except Exception:
            logger.warning("config_schema.json 读取失败，跳过配置结构校验", exc_info=True)
            _SCHEMA_CACHE = False       # 失败只记一次，别每次 load 都刷
    return _SCHEMA_CACHE or None


def validate_config(cfg: dict) -> list[str]:
    """按 config_schema.json 校验配置，返回错误描述列表（空 = 通过）。

    jsonschema 没装时返回空列表并记一次 warning：校验是增强，不是硬依赖。
    """
    schema = _load_schema()
    if not schema:
        return []
    try:
        import jsonschema
    except ImportError:
        return []
    validator = jsonschema.Draft7Validator(schema)
    return [".".join(str(p) for p in err.absolute_path) + ": " + err.message
            for err in validator.iter_errors(cfg)]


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
    errors = validate_config(user_cfg)
    if errors:
        logger.warning("配置项校验未通过（已按默认值兜底，请检查 config.json）：%s",
                       "；".join(errors[:8]))
    return _migrate(_deep_merge(DEFAULT_CONFIG, user_cfg))


def save(cfg: dict, path: str | None = None) -> None:
    """写回配置文件（保留中文，缩进 2 空格）。原子写：不会留下半截 JSON。"""
    path = _resolve_config_path(path)
    jsonio.atomic_write_json(path, cfg, indent=2)


def safe_join(base: str, rel: str) -> str:
    """把相对路径拼到 base 下，并保证结果不越出 base（防 `../` 路径穿越）。

    规则：
    - rel 为空 → 原样返回（调用方自己处理空值语义）；
    - rel 已是绝对路径 → 原样返回（绝对路径是显式选择，不算穿越）；
    - 相对路径规范化后必须落在 base 内，否则抛 ValueError。
    """
    if not rel or os.path.isabs(rel):
        return rel
    base_abs = os.path.realpath(os.path.abspath(base))
    resolved = os.path.realpath(os.path.abspath(os.path.normpath(os.path.join(base_abs, rel))))
    try:
        inside = os.path.commonpath([base_abs, resolved]) == base_abs
    except ValueError:
        inside = False        # 跨盘符时 commonpath 直接抛
    if not inside:
        raise ValueError(f"路径越出允许目录：{rel}")
    return resolved


def resolve_path(p: str) -> str:
    """相对路径按项目根目录解析，绝对路径原样返回；相对路径越出项目根时抛 ValueError。"""
    if not p:
        return p
    return p if os.path.isabs(p) else safe_join(BASE_DIR, p)
