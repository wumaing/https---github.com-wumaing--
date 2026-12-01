# -*- coding: utf-8 -*-
"""
图色脚本：步骤式执行器（P1）

一个脚本就是一份 JSON：
    {
      "version": 1,
      "name": "再来一局循环",
      "window": "Marvel Rivals",
      "loop": {"mode": "infinite", "count": 1, "interval_ms": 3000},
      "steps": [ {...}, {...} ]
    }

第一版支持的步骤（和设计文档 4.3 对齐，`if` 简化成"条件跳转"）：

    find_pic    找图：模板（可多张）+ ROI + 阈值 + 超时，任一命中即可
    find_color  找色：颜色 + 容差 + 占比门槛，适合血条/读条
    click       点击：点上一步命中的中心点，或点固定坐标
    key         按键：复用扫描码发送，可设按住时长和次数
    wait        等待：死等 ms，或等"画面稳定"
    if          条件跳转：上一步命中/没命中时跳到第 N 步

设计原则：
    1. 所有坐标都是**客户区相对坐标**，换分辨率只要等比缩放；
    2. 每步都有耗时和命中分数，日志按固定格式输出，方便对着卡住的步骤调；
    3. 窗口不在前台时绝不做识别/点击（否则对着别的程序乱点）；
    4. 线程可被 stop() 打断，点击走 click_atomic（移动+按下同一次提交）。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field

from . import config as cfg_module
from . import inputs, jsonio, vision, window

logger = logging.getLogger(__name__)

STEP_TYPES = {
    "find_pic": "找图",
    "find_color": "找色",
    "click": "点击",
    "key": "按键",
    "burst": "持续按键",
    "wait": "等待",
    "if": "条件跳转",
    "goto": "无条件跳转",
    "branch": "多分支",
}

# 一次运行最多留多少张失败截图：脚本是"一直重复"跑的，不设上限会把磁盘写满
MAX_FAIL_SHOTS = 30

FAIL_POLICIES = {"retry": "重试", "skip": "跳过", "pause": "暂停"}


def script_dir() -> str:
    """脚本目录：优先读 config 里的 settings.script_dir，默认 scripts/。

    相对路径不许越出项目根（防 `../` 穿越）；越界配置回退默认目录并记 warning。
    """
    cfg = cfg_module.load()
    name = str(cfg.get("settings", {}).get("script_dir") or "scripts")
    try:
        path = cfg_module.resolve_path(name)
    except ValueError:
        logger.warning("脚本目录配置越界（%s），已回退到 scripts/", name)
        path = os.path.join(cfg_module.BASE_DIR, "scripts")
    os.makedirs(path, exist_ok=True)
    return path


def fail_dir() -> str:
    """失败现场目录：logs/fail/，截图和同名 json 放一起。"""
    path = os.path.join(cfg_module.BASE_DIR, "logs", "fail")
    os.makedirs(path, exist_ok=True)
    return path


def latest_fail_snapshot() -> str | None:
    """最近一张失败截图（给界面的「失败截图」按钮用）；没有就返回 None。"""
    path = fail_dir()
    try:
        shots = [os.path.join(path, n) for n in os.listdir(path) if n.lower().endswith(".png")]
    except OSError:
        return None
    if not shots:
        return None
    return max(shots, key=os.path.getmtime)


def elide_path(path: str, max_len: int = 58) -> str:
    """路径太长时省略中间层级，保留盘符/首层目录和最后的文件夹 + 文件名。

    D:\\huihua\\game_auto\\scripts\\漫威争锋_血猎循环刷.json
      → D:\\huihua\\…\\scripts\\漫威争锋_血猎循环刷.json

    短路径原样返回；实在拼不出来（层级太少）才用"头尾各截一半"兜底。
    """
    text = str(path or "")
    if len(text) <= max_len:
        return text
    parts = [p for p in text.replace("/", os.sep).split(os.sep) if p]
    if len(parts) >= 3:
        prefix = "\\\\" if text.startswith("\\\\") else ""
        head = prefix + parts[0] + os.sep + parts[1]
        tail = os.sep.join(parts[-2:])
        candidate = f"{head}{os.sep}…{os.sep}{tail}"
        if len(candidate) <= max_len:
            return candidate
    keep_head = max(4, (max_len - 1) // 2)
    keep_tail = max(4, max_len - 1 - keep_head)
    return text[:keep_head] + "…" + text[-keep_tail:]


def jump_target_warning(step: dict, total: int) -> str:
    """跳转类步骤的目标越界提示；返回空串表示没问题（界面拿来标红）。"""
    kind = step.get("type")
    if kind == "goto":
        key, label = "target", "无条件跳转"
    elif kind == "if":
        key, label = "goto", "条件跳转"
    else:
        return ""
    try:
        target = int(step.get(key, 0))
    except (TypeError, ValueError):
        return f"{label}目标不是数字，不会跳转"
    if total <= 0:
        return ""
    if not 1 <= target <= total:
        return f"{label}目标第 {target} 步不存在（共 {total} 步），不会跳转"
    return ""


def _new_id(steps: list[dict]) -> int:
    return max([int(s.get("id", 0)) for s in steps] + [0]) + 1


def default_step(kind: str, steps: list[dict] | None = None) -> dict:
    """给界面用的默认步骤模板。"""
    sid = _new_id(steps or [])
    base = {"id": sid, "type": kind, "on_fail": "skip", "retry": 2}
    if kind == "find_pic":
        base.update({"templates": [], "roi": None, "threshold": 0.88,
                     "scales": [0.95, 1.0, 1.05], "timeout_ms": 3000})
    elif kind == "find_color":
        base.update({"colors": [], "tolerance": 12, "mode": "ratio",
                     "min_ratio": 0.3, "roi": None, "timeout_ms": 0})
    elif kind == "click":
        # anchor 是命中框里的相对点（0~1），默认 0.5/0.5 = 正中心，和老脚本一致；
        # 偏移再叠加：dy_pct 按框高算（"按钮下方 20%"），dy_px 按像素算（"再往下 12px"）
        base.update({"target": "last_match", "x": 0, "y": 0,
                     "button": "left", "hold_ms": 60,
                     "anchor_x": 0.5, "anchor_y": 0.5,
                     "dx_pct": 0.0, "dy_pct": 0.0, "dx_px": 0, "dy_px": 0})
    elif kind == "key":
        base.update({"key": "e", "hold_ms": 60, "repeat": 1, "interval_ms": 80})
    elif kind == "burst":
        base.update({"keys": ["right", "e"], "duration_ms": 35000,
                     "interval_ms": 1000, "hold_ms": 60})
    elif kind == "wait":
        base.update({"mode": "fixed", "ms": 1000, "stable_ms": 300,
                     "timeout_ms": 15000, "diff": 8})
    elif kind == "if":
        base.update({"cond": "found", "goto": sid + 1})
    elif kind == "goto":
        base.update({"target": sid + 1})
    elif kind == "branch":
        # 顺序试几个"找图"，谁先命中就跳到它的 goto；全都没命中 → else_goto。
        # 一个分支一条 case，roi/threshold 可以单独覆盖。
        base.update({
            "timeout_ms": 8000,
            "cases": [{"templates": [], "roi": None, "threshold": 0.88, "goto": sid + 2}],
            "else_goto": sid + 2,
        })
    return base


def step_summary(step: dict) -> str:
    """列表里显示的一行摘要。"""
    kind = step.get("type")
    if kind == "find_pic":
        names = [os.path.basename(t) for t in step.get("templates", [])]
        tpl = " / ".join(names) if names else "未选模板"
        roi = step.get("roi")
        roi_text = "ROI" if roi else "全屏"
        return f"{tpl}  阈值{float(step.get('threshold', 0.88)):.2f}  {roi_text}"
    if kind == "find_color":
        colors = "、".join(str(c) for c in step.get("colors", [])) or "未设颜色"
        if step.get("mode") == "ratio":
            return f"{colors}  占比≥{float(step.get('min_ratio', 0.3)) * 100:.0f}%"
        return f"{colors}  容差{int(step.get('tolerance', 12))}"
    if kind == "click":
        where = "上一步命中点" if step.get("target") == "last_match" else f"({step.get('x')}, {step.get('y')})"
        extra = _click_offset_text(step)
        return (f"{where}{extra}  "
                f"{({'left': '左键', 'right': '右键', 'middle': '中键'}).get(step.get('button', 'left'), '左键')}"
                f"  按住{int(step.get('hold_ms', 60))}ms")
    if kind == "key":
        return f"{str(step.get('key', '')).upper()}  按住{int(step.get('hold_ms', 60))}ms × {int(step.get('repeat', 1))}"
    if kind == "burst":
        names = "、".join(str(k).upper() for k in step.get("keys", [])) or "未设按键"
        return (f"{names}  每{int(step.get('interval_ms', 1000))}ms 一轮，"
                f"持续{int(step.get('duration_ms', 0)) / 1000:.1f}秒")
    if kind == "wait":
        if step.get("mode") == "stable":
            return f"等画面稳定 {int(step.get('stable_ms', 300))}ms（上限{int(step.get('timeout_ms', 15000))}ms）"
        return f"固定等待 {int(step.get('ms', 1000))}ms"
    if kind == "if":
        cond = "上次找图/找色命中" if step.get("cond") == "found" else "上次找图/找色没命中"
        return f"{cond} → 跳到第 {int(step.get('goto', 0))} 步"
    if kind == "goto":
        return f"直接跳到第 {int(step.get('target', 0))} 步"
    if kind == "branch":
        cases = [c for c in (step.get("cases") or []) if isinstance(c, dict)]
        parts = []
        for case in cases[:3]:
            names = "、".join(os.path.basename(t) for t in (case.get("templates") or [])[:2])
            parts.append(f"{names or '未选模板'}→{int(case.get('goto', 0))}")
        text = " / ".join(parts) if parts else "没有分支"
        if len(cases) > 3:
            text += f" 等{len(cases)}个"
        return f"{text}  都没中→第 {int(step.get('else_goto', 0))} 步"
    return kind or "未知"


def _click_offset_text(step: dict) -> str:
    """点击摘要里那截"锚点/偏移"，没设置就返回空串，保证老摘要不变。"""
    ax = float(step.get("anchor_x", 0.5))
    ay = float(step.get("anchor_y", 0.5))
    dx_pct = float(step.get("dx_pct", 0))
    dy_pct = float(step.get("dy_pct", 0))
    dx_px = float(step.get("dx_px", 0))
    dy_px = float(step.get("dy_px", 0))
    parts = []
    if abs(ax - 0.5) > 1e-6 or abs(ay - 0.5) > 1e-6:
        parts.append(f"锚点{ax:.2f},{ay:.2f}")
    if abs(dx_pct) > 1e-6 or abs(dy_pct) > 1e-6:
        parts.append(f"偏移{dx_pct * 100:+.0f}%/{dy_pct * 100:+.0f}%")
    if abs(dx_px) > 1e-6 or abs(dy_px) > 1e-6:
        parts.append(f"偏移{dx_px:+.0f}/{dy_px:+.0f}px")
    return ("（" + "，".join(parts) + "）") if parts else ""


def _slug(text: str, limit: int = 24) -> str:
    """把失败信息压成能当文件名的片段：去掉路径分隔符和冒号这类字符。"""
    keep = []
    for ch in str(text):
        # 除了字母数字和连字符，一律换成下划线：路径分隔符、冒号、空格都不会带进文件名
        keep.append(ch if (ch.isalnum() or ch in "-_") else "_")
        if len(keep) >= limit:
            break
    cleaned = "".join(keep).strip("_")
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned


@dataclass
class StepResult:
    ok: bool = False
    score: float = 0.0
    cx: int = 0
    cy: int = 0
    ms: float = 0.0
    message: str = ""
    extra: dict = field(default_factory=dict)


class ScriptRunner(threading.Thread):
    """把 steps 跑起来；单步调试用 single_index。"""

    def __init__(self, script: dict, hwnd: int | None, settings: dict | None = None,
                 log=None, on_step=None, on_result=None, on_done=None,
                 single_index: int | None = None):
        super().__init__(daemon=True, name="ScriptRunner")
        self.script = script or {}
        self.steps = list(self.script.get("steps", []))
        self.hwnd = hwnd
        self.settings = dict(settings or {})
        self.log = log or logging.getLogger("script")
        self.on_step = on_step
        self.on_result = on_result
        self.on_done = on_done
        self.single_index = single_index

        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.current = -1
        self.results: dict[int, StepResult] = {}
        self.last_match: dict | None = None
        self._last_ok = False
        self._last_detect_ok = False      # 只记录"上一次找图/找色"是否命中，供 if 步骤使用
        self._last_goto_used = False
        self._goto_index = -1
        self._grabber: vision.ScreenGrabber | None = None
        self._templates = vision.TemplateCache()
        self._fail_shots = 0          # 本次运行已经存了几张失败截图（有上限）
        self._fail_keys: set[tuple[int, str]] = set()   # 已存过的 (步号, 原因)，防重复

    # ------------------------------------------------------------------
    # 对外控制
    # ------------------------------------------------------------------
    def stop(self) -> None:
        self.stop_event.set()

    def pause(self) -> None:
        self.pause_event.set()

    def resume(self) -> None:
        self.pause_event.clear()

    @property
    def paused(self) -> bool:
        return self.pause_event.is_set()

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------
    def run(self) -> None:
        try:
            self._grabber = vision.ScreenGrabber()
        except Exception as exc:
            self.log.error("截图器初始化失败：%s", exc)
            self._done()
            return

        try:
            if self.single_index is not None:
                ok = self._exec_index(int(self.single_index))
                self.log.info("单步执行结束：%s", "成功" if ok else "失败")
                return

            loop = self.script.get("loop", {}) or {}
            infinite = str(loop.get("mode", "infinite")) != "count"
            total_rounds = max(1, int(loop.get("count", 1) or 1))
            interval = max(0.0, float(loop.get("interval_ms", 0) or 0)) / 1000.0

            round_index = 0
            while not self.stop_event.is_set():
                round_index += 1
                if not infinite and round_index > total_rounds:
                    break
                self.log.info("—— 第 %d 轮开始 ——", round_index)

                goto = None
                index = 0
                while index < len(self.steps):
                    if self.stop_event.is_set():
                        break
                    self._wait_while_paused()
                    if self.stop_event.is_set():
                        break
                    ok = self._exec_index(index)
                    # if / goto / branch 都靠 _last_goto_used + _goto_index 表达跳转，
                    # 这里不再按类型判断，新加的跳转步骤才不会漏
                    if ok and self._last_goto_used:
                        target = self._goto_index
                        self._last_goto_used = False
                        if 0 <= target < len(self.steps):
                            index = target
                            continue
                    index += 1

                if interval and not self.stop_event.is_set():
                    self._sleep(interval)
        except Exception as exc:                       # pragma: no cover
            self.log.exception("脚本线程异常：%s", exc)
        finally:
            self._done()

    def _done(self):
        if self._grabber:
            self._grabber.close()
            self._grabber = None
        try:
            inputs.release_all()
        except Exception:
            pass
        if self.on_done:
            try:
                self.on_done()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 单步
    # ------------------------------------------------------------------
    def _should_snapshot(self, index: int, step: dict) -> bool:
        """这一步失败了，值不值得留现场？

        关键是分清"失败"和"分支"。像 `find_pic 找再来一局 → if 没找到就跳第 5 步`
        这种写法，没找到是**正常流程**（on_fail=skip + 下一步是 if），
        每轮都截图等于把磁盘写满，还全是没用的。
        """
        flag = step.get("snapshot", "auto")
        if flag is False or flag == "off":
            return False
        if flag is True or flag == "always":
            return True
        # auto：被紧跟着的 if 消费掉结果的探测步骤，不算失败
        if str(step.get("on_fail", "skip")) != "skip":
            return True
        nxt = self.steps[index + 1] if index + 1 < len(self.steps) else None
        if isinstance(nxt, dict) and nxt.get("type") == "if":
            return False
        return True

    def _exec_index(self, index: int) -> bool:
        if index < 0 or index >= len(self.steps):
            return False
        step = self.steps[index]
        self.current = index
        if self.on_step:
            try:
                self.on_step(index)
            except Exception:
                pass

        started = time.perf_counter()
        kind = step.get("type")
        try:
            if kind == "find_pic":
                result = self._do_find_pic(step)
            elif kind == "find_color":
                result = self._do_find_color(step)
            elif kind == "click":
                result = self._do_click(step)
            elif kind == "key":
                result = self._do_key(step)
            elif kind == "burst":
                result = self._do_burst(step)
            elif kind == "wait":
                result = self._do_wait(step)
            elif kind == "if":
                result = self._do_if(step)
            elif kind == "goto":
                result = self._do_goto(step)
            elif kind == "branch":
                result = self._do_branch(step)
            else:
                result = StepResult(ok=False, message=f"未知步骤类型 {kind}")
        except Exception as exc:
            result = StepResult(ok=False, message=f"异常：{exc}")

        result.ms = (time.perf_counter() - started) * 1000.0
        self._last_ok = bool(result.ok)
        self.results[index] = result
        self.log.info("[步骤%d] %s %s 用时%.0fms",
                      index + 1, kind, result.message, result.ms)
        if self.on_result:
            try:
                self.on_result(index, result)
            except Exception:
                pass

        if not result.ok and self.single_index is None:
            policy = str(step.get("on_fail", "skip"))
            if policy == "pause":
                self.log.warning("[步骤%d] 失败，按设置暂停。改好后继续即可", index + 1)
                self.pause_event.set()
                self._wait_while_paused()
            elif policy == "retry":
                times = max(1, int(step.get("retry", 2) or 1))
                for attempt in range(times):
                    if self.stop_event.is_set():
                        break
                    self._sleep(0.25)
                    if self._exec_once_more(step, index):
                        return True
                result = self.results.get(index, result)

        # 重试也救不回来才算"最终失败"：这时候留现场，否则事后只能靠一行"未命中"猜
        if not result.ok and self._should_snapshot(index, step):
            self._snapshot_failure(index, step, result)
        return bool(result.ok)

    def _exec_once_more(self, step, index) -> bool:
        """on_fail=retry 时再来一次（不再递归处理失败策略，避免死循环）。"""
        started = time.perf_counter()
        kind = step.get("type")
        if kind == "find_pic":
            result = self._do_find_pic(step)
        elif kind == "find_color":
            result = self._do_find_color(step)
        elif kind == "click":
            result = self._do_click(step)
        elif kind == "key":
            result = self._do_key(step)
        elif kind == "wait":
            result = self._do_wait(step)
        elif kind == "branch":
            result = self._do_branch(step)
        else:
            result = StepResult(ok=False, message="该步骤不支持重试")
        result.ms = (time.perf_counter() - started) * 1000.0
        self.results[index] = result
        self.log.info("[步骤%d] 重试 %s 用时%.0fms", index + 1, result.message, result.ms)
        if result.ok:
            self._last_ok = True
        return bool(result.ok)

    # ------------------------------------------------------------------
    # 各类步骤实现
    # ------------------------------------------------------------------
    def _match_templates(self, step: dict):
        """抓一帧，按 step 里的模板列表 + ROI 找一遍。

        返回 (best, err)：best = (cx, cy, w, h, score, path)，坐标已换算成客户区；
        截图失败时 best=None、err 是原因。找图和多分支共用这一份，免得两套逻辑跑偏。
        """
        shot, offset_x, offset_y, _roi = self._grab_client(step.get("roi"))
        if shot is None:
            return None, "截图失败"
        threshold = float(step.get("threshold", 0.88))
        scales = tuple(float(s) for s in (step.get("scales") or [1.0]))
        cur_w = self._client_width()
        best = None
        for path in [t for t in step.get("templates", []) if t]:
            tpl = self._templates.get(path)
            if tpl is None:
                continue
            # 模板记过"录制时客户区宽"就按当前宽度自动缩放，否则用步骤里的档位
            tpl_scales = vision.auto_scales(path, cur_w, fallback=scales)
            found = vision.find_best(shot, tpl, threshold=threshold, scales=tpl_scales)
            if not found:
                continue
            cand = (found[0] + offset_x, found[1] + offset_y,
                    found[2], found[3], found[4], path)
            if best is None or cand[4] > best[4]:
                best = cand
        return best, None

    def _do_find_pic(self, step: dict) -> StepResult:
        templates = [t for t in step.get("templates", []) if t]
        if not templates:
            return StepResult(ok=False, message="没选模板")
        threshold = float(step.get("threshold", 0.88))
        roi = step.get("roi")
        timeout = max(0, int(step.get("timeout_ms", 3000)))
        deadline = time.perf_counter() + timeout / 1000.0
        best_result = StepResult(ok=False, message="未命中")
        self._last_detect_ok = False

        while True:
            if self.stop_event.is_set():
                return StepResult(ok=False, message="已停止")
            self._wait_while_paused()
            if not self._ensure_window():
                return StepResult(ok=False, message="窗口不在前台")

            best, err = self._match_templates(step)
            if err:
                return StepResult(ok=False, message=err)
            if best:
                cx, cy, w, h, score, path = best
                hit = score >= threshold
                message = (f"{os.path.basename(path)} 分数{score:.3f} "
                           f"{'命中' if hit else '未达阈值'}({cx},{cy})"
                           + (f" ROI{roi}" if roi else ""))
                if hit:
                    self.last_match = {"cx": cx, "cy": cy, "w": w, "h": h,
                                       "score": score, "template": path}
                    self._last_detect_ok = True
                    return StepResult(ok=True, score=score, cx=cx, cy=cy, message=message)
                self._last_detect_ok = False
                best_result = StepResult(ok=False, score=score, cx=cx, cy=cy, message=message)

            if time.perf_counter() >= deadline:
                return best_result
            self._sleep(0.12)

    def _do_find_color(self, step: dict) -> StepResult:
        colors = [c for c in step.get("colors", []) if str(c).strip()]
        if not colors:
            return StepResult(ok=False, message="没设颜色")
        if not self._ensure_window():
            return StepResult(ok=False, message="窗口不在前台")

        shot, offset_x, offset_y, roi = self._grab_client(step.get("roi"))
        if shot is None:
            return StepResult(ok=False, message="截图失败")

        found = vision.find_color(shot, colors,
                                  tolerance=int(step.get("tolerance", 12)),
                                  mode=str(step.get("mode", "ratio")),
                                  min_ratio=float(step.get("min_ratio", 0.3)))
        cx = found["cx"] + offset_x
        cy = found["cy"] + offset_y
        message = (f"{found.get('color')} 占比{found['ratio'] * 100:.1f}% "
                   f"像素{found['count']} ({cx},{cy})")
        if found["hit"]:
            self.last_match = {"cx": cx, "cy": cy, "w": found["width"],
                               "h": found["height"], "score": found["ratio"],
                               "template": "color"}
            self._last_detect_ok = True
            return StepResult(ok=True, score=found["ratio"], cx=cx, cy=cy, message=message)
        self._last_detect_ok = False
        return StepResult(ok=False, score=found["ratio"], cx=cx, cy=cy, message=message)

    def _resolve_click_point(self, step: dict) -> tuple[int, int]:
        """把「命中框 + 锚点 + 偏移」算成一个客户区坐标。

        默认 anchor 0.5/0.5、偏移全 0，算出来就是命中框正中心——和改之前一模一样，
        老脚本不用动。anchor 是框内的相对点（0,0 = 左上角，1,1 = 右下角），
        dx_pct/dy_pct 再按框宽高的百分比叠加，dx_px/dy_px 按像素叠加。
        """
        match = self.last_match or {}
        cx = float(match.get("cx", 0) or 0)
        cy = float(match.get("cy", 0) or 0)
        w = float(match.get("w", 0) or 0)
        h = float(match.get("h", 0) or 0)
        ax = float(step.get("anchor_x", 0.5))
        ay = float(step.get("anchor_y", 0.5))
        x = (cx - w / 2.0) + w * ax + w * float(step.get("dx_pct", 0)) + float(step.get("dx_px", 0))
        y = (cy - h / 2.0) + h * ay + h * float(step.get("dy_pct", 0)) + float(step.get("dy_px", 0))
        return int(round(x)), int(round(y))

    def _do_click(self, step: dict) -> StepResult:
        if str(step.get("target", "last_match")) == "last_match":
            if not self.last_match:
                return StepResult(ok=False, message="上一步没有命中点")
            x, y = self._resolve_click_point(step)
        else:
            x, y = int(step.get("x", 0)), int(step.get("y", 0))

        if not self._ensure_window():
            return StepResult(ok=False, message="窗口不在前台")

        jitter_x = int(self.settings.get("jitter_x", 0) or 0)
        jitter_y = int(self.settings.get("jitter_y", 0) or 0)
        if jitter_x or jitter_y:
            import random
            x += random.randint(-jitter_x, jitter_x)
            y += random.randint(-jitter_y, jitter_y)

        sx, sy = self._to_screen(x, y)
        hold = max(20, int(step.get("hold_ms", self.settings.get("press_ms", 60))))
        button = str(step.get("button", "left"))
        if bool(step.get("atomic", False)):
            # 一次性注入（移动+按下同一批）：全屏独占游戏用来防光标被拉回。
            # 但游戏 UI 需要一帧刷新 hover，太快反而点空，所以默认不用它。
            inputs.click_atomic(sx, sy, button=button, hold_ms=hold)
            return StepResult(ok=True, cx=x, cy=y,
                              message=f"点击客户区({x},{y}) → 屏幕({sx},{sy}) [一次注入]")
        # 默认：先把光标稳稳放到位，等界面刷新一帧，再原地按下去。
        settle = max(0, int(step.get("settle_ms", 120)))
        inputs.move_to(sx, sy)
        self._sleep(settle / 1000.0)
        inputs.mouse_press(button, hold_ms=hold)
        return StepResult(ok=True, cx=x, cy=y,
                          message=f"点击客户区({x},{y}) → 屏幕({sx},{sy}) [定位{settle}ms后按{button}]")

    def _do_key(self, step: dict) -> StepResult:
        key = str(step.get("key", "")).strip()
        if not key:
            return StepResult(ok=False, message="没设按键")
        if inputs.is_blocked_system_key(key):
            self.log.warning("[安全] 按键 %s 属于系统键，已过滤不发送", key.upper())
            return StepResult(ok=False, message=f"系统键 {key.upper()} 已过滤，未发送")
        if not self._ensure_window():
            return StepResult(ok=False, message="窗口不在前台")
        hold = max(10, int(step.get("hold_ms", self.settings.get("press_ms", 60))))
        repeat = max(1, int(step.get("repeat", 1)))
        gap = max(0, int(step.get("interval_ms", 80))) / 1000.0
        for index in range(repeat):
            if self.stop_event.is_set():
                break
            inputs.press(key, hold_ms=hold)
            if index < repeat - 1 and gap:
                self._sleep(gap)
        return StepResult(ok=True, message=f"按键 {key.upper()} × {repeat}")

    def _do_burst(self, step: dict) -> StepResult:
        """持续一段时间，每 interval_ms 把 keys 里的键轮流按一遍。

        给"技能持续 35 秒、期间一直输出"这种场景用；不能一次按住 35 秒，
        那样中间的右键/E 根本插不进去。
        """
        keys = [str(k).strip() for k in step.get("keys", []) if str(k).strip()]
        blocked = [k for k in keys if inputs.is_blocked_system_key(k)]
        if blocked:
            self.log.warning("[安全] 持续按键里的系统键 %s 已过滤",
                             "、".join(k.upper() for k in blocked))
            keys = [k for k in keys if not inputs.is_blocked_system_key(k)]
        if not keys:
            return StepResult(ok=False,
                              message="没设按键" if not blocked else "按键全是系统键，已全部过滤")
        duration = max(0, int(step.get("duration_ms", 5000)))
        interval = max(50, int(step.get("interval_ms", 1000)))
        hold = max(10, int(step.get("hold_ms", self.settings.get("press_ms", 60))))

        if not self._ensure_window():
            return StepResult(ok=False, message="未绑定目标窗口或窗口不在前台，已中断")

        end = time.perf_counter() + duration / 1000.0
        rounds = 0
        taps = 0
        while time.perf_counter() < end:
            if self.stop_event.is_set():
                break
            self._wait_while_paused()
            if not self._ensure_window():
                return StepResult(ok=False, message="窗口不在前台，已中断")
            for key in keys:
                if self.stop_event.is_set():
                    break
                inputs.press(key, hold_ms=hold)
                taps += 1
            rounds += 1
            remain = end - time.perf_counter()
            if remain <= 0:
                break
            self._sleep(min(interval / 1000.0, remain))
        names = "/".join(k.upper() for k in keys)
        return StepResult(ok=True, message=f"{names} 持续{duration / 1000:.1f}秒，{rounds}轮共{taps}次")

    def _do_goto(self, step: dict) -> StepResult:
        """无条件跳转：不做任何判断，直接跳。

        目标越界（<1 或 >总步数）时不跳，只记一条警告——静默往下走会让人
        以为"跳转生效了"，脚本跑到哪一步完全没法解释。
        """
        total = len(self.steps)
        try:
            target = int(step.get("target", 0))
        except (TypeError, ValueError):
            target = 0
        if not 1 <= target <= total:
            self.log.warning("[步骤%d] 无条件跳转目标「第 %s 步」不合法（共 %d 步），"
                             "本次不跳转，继续执行下一步",
                             self.current + 1, step.get("target"), total)
            return StepResult(ok=True,
                              message=f"目标第 {step.get('target')} 步不存在（共 {total} 步），不跳转")
        self._last_goto_used = True
        self._goto_index = target - 1
        return StepResult(ok=True, message=f"跳到第 {target} 步")

    def _do_branch(self, step: dict) -> StepResult:
        """顺序试几个「找图」，谁先命中就跳到它的 goto；全都没命中就跳 else_goto。

        解决的是"结算 / 胜利 / 跳过按钮三种状态可能同时出现"这类场景：
        以前只能死等 3 秒再找一张图，找不到就跳过，现在等于一次探测多个候选。
        """
        cases = [c for c in (step.get("cases") or []) if isinstance(c, dict)]
        if not cases:
            return StepResult(ok=False, message="没有分支")
        timeout = max(0, int(step.get("timeout_ms", 8000)))
        deadline = time.perf_counter() + timeout / 1000.0
        self._last_detect_ok = False
        best_result = StepResult(ok=False, message="全部分支未命中")

        while True:
            if self.stop_event.is_set():
                return StepResult(ok=False, message="已停止")
            self._wait_while_paused()
            if not self._ensure_window():
                return StepResult(ok=False, message="窗口不在前台")

            for case in cases:
                # case 里的 templates / roi / threshold 覆盖外层默认值，一条分支一套参数
                best, err = self._match_templates({**step, **case})
                if err:
                    return StepResult(ok=False, message=err)
                if not best:
                    continue
                cx, cy, w, h, score, path = best
                threshold = float(case.get("threshold", step.get("threshold", 0.88)))
                if score < threshold:
                    best_result = StepResult(ok=False, score=score, cx=cx, cy=cy,
                                             message=f"{os.path.basename(path)} 分数{score:.3f} 未达阈值")
                    continue
                self.last_match = {"cx": cx, "cy": cy, "w": w, "h": h,
                                   "score": score, "template": path}
                self._last_detect_ok = True
                target = int(case.get("goto", 0)) - 1
                self._last_goto_used = True
                self._goto_index = target
                return StepResult(ok=True, score=score, cx=cx, cy=cy,
                                  message=(f"{os.path.basename(path)} 分数{score:.3f} "
                                           f"→ 跳到第 {target + 1} 步"))

            if time.perf_counter() >= deadline:
                else_goto = int(step.get("else_goto", 0)) - 1
                if else_goto < 0:
                    return best_result
                self._last_goto_used = True
                self._goto_index = else_goto
                return StepResult(ok=True, message=f"全部分支超时 → 跳到第 {else_goto + 1} 步")
            self._sleep(0.15)

    def _do_wait(self, step: dict) -> StepResult:
        if str(step.get("mode", "fixed")) == "stable":
            return self._wait_stable(step)
        ms = max(0, int(step.get("ms", 1000)))
        self._sleep(ms / 1000.0)
        return StepResult(ok=True, message=f"等待 {ms}ms")

    def _wait_stable(self, step: dict) -> StepResult:
        """连续两帧差异小于阈值，并且持续 stable_ms，才算画面稳定。"""
        stable_ms = max(50, int(step.get("stable_ms", 300)))
        timeout_ms = max(stable_ms, int(step.get("timeout_ms", 15000)))
        threshold = float(step.get("diff", 8))
        deadline = time.perf_counter() + timeout_ms / 1000.0
        prev = None
        stable_since = None
        last_diff = 255.0

        while time.perf_counter() < deadline:
            if self.stop_event.is_set():
                return StepResult(ok=False, message="已停止")
            self._wait_while_paused()
            if not self._ensure_window():
                return StepResult(ok=False, message="窗口不在前台")
            shot, _, _, _ = self._grab_client(None)
            if shot is None:
                return StepResult(ok=False, message="截图失败")
            if prev is not None:
                last_diff = vision.frame_diff(prev, shot)
                if last_diff <= threshold:
                    if stable_since is None:
                        stable_since = time.perf_counter()
                    elif (time.perf_counter() - stable_since) * 1000 >= stable_ms:
                        return StepResult(ok=True, score=last_diff,
                                          message=f"画面已稳定（帧差{last_diff:.1f}）")
                else:
                    stable_since = None
            prev = shot
            self._sleep(0.1)
        return StepResult(ok=False, score=last_diff,
                          message=f"等稳定超时（最后帧差{last_diff:.1f}）")

    def _do_if(self, step: dict) -> StepResult:
        cond = str(step.get("cond", "found"))
        # 这里判的是"上一次找图/找色"的结果，不是上一条命令；
        # 否则中间夹一个 wait，条件就永远成立了。
        ok = self._last_detect_ok if cond == "found" else (not self._last_detect_ok)
        if ok:
            self._last_goto_used = True
            self._goto_index = int(step.get("goto", 0)) - 1
            return StepResult(ok=True, message=f"条件成立 → 跳到第 {step.get('goto')} 步")
        return StepResult(ok=True, message="条件不成立，继续下一步")

    # ------------------------------------------------------------------
    # 工具
    # ------------------------------------------------------------------
    def _snapshot_failure(self, index: int, step: dict, result: StepResult) -> None:
        """失败现场留证据：一张截图 + 一份同名 json（分数、阈值、ROI、模板）。

        没有这一步，事后只能对着"未命中"三个字猜：是模板过期、ROI 圈错了、
        还是窗口跑到后台了。截图尽量走窗口抓图（被遮挡也能抓），抓不到再退到全屏。
        """
        if self._fail_shots >= MAX_FAIL_SHOTS:
            return
        # 同一个步骤 + 同一个原因只存一次：脚本是循环跑的，同一个"未命中"能刷几十遍
        key = (index, str(result.message))
        if key in self._fail_keys:
            return
        shot = None
        try:
            shot, _, _, _ = self._grab_client(None)
        except Exception:
            shot = None
        if shot is None:
            try:
                if self._grabber is None:
                    self._grabber = vision.ScreenGrabber()
                shot = self._grabber.grab()
            except Exception:
                shot = None
        if shot is None:
            return

        stamp = time.strftime("%Y%m%d-%H%M%S")
        tag = _slug(result.message) or "fail"
        base = os.path.join(fail_dir(), f"{stamp}_step{index + 1:02d}_{tag}")
        shot = vision.fit_width(shot, 1280)      # 2560 宽的客户区不适合整张存
        if not vision.imwrite_unicode(base + ".png", shot):
            return
        self._fail_shots += 1
        self._fail_keys.add(key)
        height, width = shot.shape[:2]
        payload = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "step": index + 1,
            "type": step.get("type"),
            "message": result.message,
            "score": round(float(result.score), 4),
            "cx": result.cx,
            "cy": result.cy,
            "threshold": step.get("threshold"),
            "templates": step.get("templates"),
            "roi": step.get("roi"),
            "cases": [{"templates": c.get("templates"), "goto": c.get("goto")}
                      for c in (step.get("cases") or []) if isinstance(c, dict)],
            "capture_size": [width, height],
        }
        try:
            with open(base + ".json", "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except OSError:
            pass
        result.extra["snapshot"] = base + ".png"
        self.log.warning("[步骤%d] 失败现场已存：%s.png", index + 1, base)

    def _ensure_window(self) -> bool:
        if not self.hwnd:
            # 没绑窗口时坐标是裸屏幕坐标、前台守卫形同虚设，
            # 键鼠会落在任意前台窗口上（含系统"运行"框）——宁可不跑，绝不绕过守卫
            self.log.error("未绑定目标窗口，拒绝运行（请在顶栏「窗口」里选择游戏窗口）")
            self.stop_event.set()
            return False
        if not window.is_alive(self.hwnd):
            self.log.error("目标窗口已关闭")
            self.stop_event.set()
            return False
        if window.is_foreground(self.hwnd):
            return True
        window.activate(self.hwnd)
        return window.is_foreground(self.hwnd)

    def _grab_client(self, roi):
        if self.hwnd:
            bbox = window.client_bbox_screen(self.hwnd)
        else:
            bbox = None
        screen = self._grabber.grab(bbox)
        if screen is None or screen.size == 0:
            return None, 0, 0, roi
        area, offset_x, offset_y = vision.crop_region(screen, roi)
        return area, offset_x, offset_y, roi

    def _to_screen(self, x: int, y: int) -> tuple[int, int]:
        if not self.hwnd:
            # 无 hwnd 时裸返回屏幕坐标 = 往任意前台窗口上点，直接报错退出
            raise RuntimeError("未绑定目标窗口，拒绝换算屏幕坐标")
        return window.client_to_screen(self.hwnd, x, y)

    def _client_width(self) -> int:
        """当前客户区宽度，用于模板自动缩放；拿不到返回 0（不缩放）。"""
        if not self.hwnd:
            return 0
        try:
            return int(window.get_client_size(self.hwnd)[0])
        except Exception:
            return 0

    def _sleep(self, seconds: float) -> None:
        """可被 stop 打断的 sleep。"""
        end = time.perf_counter() + max(0.0, seconds)
        while True:
            if self.stop_event.is_set():
                return
            remain = end - time.perf_counter()
            if remain <= 0:
                return
            time.sleep(min(0.02, remain))

    def _wait_while_paused(self) -> None:
        while self.pause_event.is_set() and not self.stop_event.is_set():
            time.sleep(0.05)


# ======================================================================
# 脚本文件读写
# ======================================================================
def list_scripts() -> list[dict]:
    """列出 scripts/*.json，按修改时间倒序。"""
    folder = script_dir()
    items = []
    for name in os.listdir(folder):
        if not name.lower().endswith(".json"):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            items.append({
                "name": data.get("name") or os.path.splitext(name)[0],
                "path": path,
                "steps": len(data.get("steps", [])),
                "mtime": os.path.getmtime(path),
            })
        except Exception:
            continue
    items.sort(key=lambda item: item["mtime"], reverse=True)
    return items


def save_script(script: dict, path: str | None = None) -> str:
    """保存脚本，没给路径就按名字生成到 scripts/。"""
    folder = script_dir()
    if not path:
        safe = "".join(ch for ch in str(script.get("name") or "脚本")
                       if ch not in '\\/:*?"<>|').strip() or "脚本"
        path = os.path.join(folder, f"{safe}.json")
    # 原子写：写到一半被杀进程也不会留下半截 JSON（旧文件留一份 .bak）
    jsonio.atomic_write_json(path, script, indent=2)
    return path


def load_script(path: str) -> dict | None:
    """读脚本 JSON；读不动或结构不合法都返回 None 并记 warning（界面靠 if not data 兜底）。

    结构白名单：顶层必须是对象；version 必须是整数、name 必须是字符串（出现的话）；
    steps 必须是"步骤对象"的列表。坏结构直接拒载，免得 UI 拿字符串 steps 渲染到崩。
    """
    data, error = jsonio.read_json(path)
    if error is not None:
        logger.warning("脚本读取失败（%s）：%s", path, error)
        return None
    if not _valid_script_data(data, path):
        return None
    return data


def _valid_script_data(data, path: str) -> bool:
    if not isinstance(data, dict):
        logger.warning("脚本结构非法（顶层不是 JSON 对象）：%s", path)
        return False
    if "version" in data and not isinstance(data["version"], int):
        logger.warning("脚本结构非法（version 不是整数）：%s", path)
        return False
    if "name" in data and not isinstance(data["name"], str):
        logger.warning("脚本结构非法（name 不是字符串）：%s", path)
        return False
    steps = data.get("steps")
    if steps is not None and (
            not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps)):
        logger.warning("脚本结构非法（steps 不是步骤列表）：%s", path)
        return False
    return True


def delete_script(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except Exception:
        return False

