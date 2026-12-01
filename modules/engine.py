# -*- coding: utf-8 -*-
"""
核心引擎：状态机 + 技能调度 + 异常保护。

整体只有两个状态，逻辑极简但足够稳：

    ┌─────────────┐  识别到"开始游戏/再来一次"按钮  ┌──────────────┐
    │  wait_entry  │ ───────────────────────────────▶│   in_game    │
    │ 等待并点击入口 │◀─────────────────────────────── │ 按冷却循环放技能 │
    └─────────────┘        按钮重新出现              └──────────────┘

判断"是否进入战斗"不去读游戏内存、也不做复杂图像分析，
而是用最朴素的办法：**入口按钮还在不在**。
按钮在 -> 说明在选人/结算页 -> 点它；按钮不在 -> 说明局内 -> 放技能。
这个判据对"开局"和"再来一次"两种情况都成立，所以一套逻辑吃两页。
"""
from __future__ import annotations

import logging
import os
import random
import threading
import time

from . import config as cfg_module
from . import inputs, vision, window


class GameAutoEngine:
    def __init__(self, cfg: dict, dry_run: bool = False):
        self.cfg = cfg
        self.dry_run = dry_run
        self.log = logging.getLogger("engine")

        self.hwnd: int | None = None
        self.mode: str = "unknown"
        self.grabber = vision.ScreenGrabber()
        self.templates = vision.TemplateCache()

        # 运行期技能表：在配置基础上加计时字段
        self.skills: list[dict] = []
        for item in cfg.get("skills", []):
            skill = dict(item)
            skill.setdefault("next_time", 0.0)
            skill.setdefault("count", 0)
            skill.setdefault("broken", False)
            self.skills.append(skill)

        self.state = "wait_entry"
        self.stats = {
            "entry_clicks": 0,
            "skill_presses": 0,
            "best_score": 0.0,
            "started_at": time.time(),
        }
        self._last_click_time = 0.0
        self._last_click = {"template": None, "x": 0, "y": 0, "time": 0.0, "warned": 0.0}
        self._grace_until = 0.0          # 点击入口后的保护期：这段时间内不放技能
        self._next_entry_check = 0.0
        self._next_activate_check = 0.0
        self._next_heartbeat = time.time() + 30
        self._next_window_warn = 0.0
        self._last_entry_seen = time.time()
        self._corner_armed = False      # 鼠标是否曾离开过左上角（离开后才允许触发急停）
        self._corner_since: float | None = None

    # ------------------------------------------------------------------
    # 窗口
    # ------------------------------------------------------------------
    def _ensure_window(self) -> bool:
        """确保窗口句柄有效；失效时按配置重新查找。"""
        if self.hwnd and window.is_alive(self.hwnd):
            return True
        keyword = (self.cfg["window"].get("title_keyword") or "").strip()
        hwnd = window.resolve_window(keyword)
        if not hwnd:
            # 限流：每 10 秒最多提示一次，避免刷屏
            now = time.time()
            if now >= self._next_window_warn:
                self._next_window_warn = now + 10
                if keyword:
                    fg = window.win32gui.GetWindowText(window.win32gui.GetForegroundWindow())
                    self.log.warning("找不到标题包含「%s」的窗口（当前前台是「%s」）。"
                                     "不会退化成对前台窗口操作，请在界面里重新选择目标窗口",
                                     keyword, window.mask_title(fg))
                else:
                    self.log.warning("没有可用的目标窗口：请先切到游戏窗口，或在界面里指定窗口")
            return False
        self.hwnd = hwnd
        title = window.win32gui.GetWindowText(hwnd)
        self.mode = window.detect_mode(hwnd)
        self.log.info("已绑定窗口：%s（hwnd=%s，模式=%s）",
                      window.mask_title(title), hwnd, window.MODE_TEXT.get(self.mode, self.mode))
        self._probe_capture()
        return True

    def _probe_capture(self) -> None:
        """
        绑定窗口后立刻截一帧做自检。
        独占全屏时截出来通常是纯黑，提前发现比跑一半才发现强。
        """
        try:
            image = self.grabber.grab(self._client_bbox())
            mean = float(image.mean())
            self.log.info("截图自检通过：%dx%d，平均亮度 %.1f", image.shape[1], image.shape[0], mean)
            if mean < 2.0:
                self.log.warning("截图接近纯黑：游戏可能是「独占全屏」。请改成「无边框窗口化」，"
                                 "否则入口按钮识别和坐标点击都会失效。")
        except Exception as exc:
            self.log.warning("截图失败：%s", exc)

    def _client_bbox(self) -> tuple[int, int, int, int]:
        return window.client_bbox_screen(self.hwnd)

    # ------------------------------------------------------------------
    # 入口按钮识别
    # ------------------------------------------------------------------
    def _detect_entry(self) -> dict | None:
        """
        截一张客户区图，逐个模板做多尺度匹配，返回得分最高的结果。
        返回值坐标是**客户区坐标**，点击前再转屏幕坐标。
        """
        # 截图截的是"屏幕这一块区域"，不是"窗口内容"。
        # 游戏不在前台时，截到的是压在上面的聊天窗/资源管理器 —— 这样匹配出来的结果一定是错的，
        # 所以干脆不判，返回 None 让上层去把游戏切前台。
        if not window.is_foreground(self.hwnd):
            return None

        bbox = self._client_bbox()
        screen = self.grabber.grab(bbox)
        if screen is None or screen.size == 0:
            return None

        region = self.cfg["entry"].get("search_region")
        area, offset_x, offset_y = vision.crop_region(screen, region)

        threshold = float(self.cfg["entry"].get("threshold", 0.85))
        scales = tuple(self.cfg["entry"].get("scales") or (1.0,))
        best = None

        for path in self.cfg["entry"].get("templates", []):
            tpl = self.templates.get(path)
            if tpl is None:
                continue
            found = vision.find_best(area, tpl, threshold=threshold, scales=scales)
            if not found:
                continue
            if best is None or found[4] > best["score"]:
                best = {
                    "cx": found[0] + offset_x,
                    "cy": found[1] + offset_y,
                    "w": found[2],
                    "h": found[3],
                    "score": found[4],
                    "scale": found[5],
                    "template": path,
                }

        if best:
            self.stats["best_score"] = max(self.stats["best_score"], best["score"])
        return best

    def _click_entry(self, hit: dict) -> None:
        """把客户区命中点转成屏幕坐标并点击。"""
        # 关键保护：窗口不在前台时绝不点击，否则会点到别的程序上
        if not window.is_foreground(self.hwnd):
            window.activate(self.hwnd)
        if not window.is_foreground(self.hwnd):
            self.log.warning("目标窗口不在前台，跳过本次点击（避免误点其它程序）")
            self._last_click_time = time.time()
            return

        screen_x, screen_y = window.client_to_screen(self.hwnd, hit["cx"], hit["cy"])
        jitter = int(self.cfg["entry"].get("click_jitter_px", 0))
        if jitter:
            screen_x += random.randint(-jitter, jitter)
            screen_y += random.randint(-jitter, jitter)
        # 关键：必须一次性提交"移动+按下"。
        # 全屏游戏会用原始输入不停把系统光标拉回自己的位置，
        # 如果先慢慢移动再点击，中间光标已被游戏改掉，点击就落到别处（"识别对了却点不到"的根因）。
        # 保持时长在 45~90ms 之间随机，接近真人按下的手感。
        hold = random.randint(45, 90)
        self.log.info("识别到入口按钮[%s] 分数=%.3f 位置=(%d,%d) → 屏幕(%d,%d)",
                      os.path.basename(hit["template"]), hit["score"],
                      hit["cx"], hit["cy"], screen_x, screen_y)
        if self.dry_run:
            self.log.info("[dry-run] 跳过实际点击 (%d,%d)", screen_x, screen_y)
        else:
            inputs.click_atomic(screen_x, screen_y, hold_ms=hold)
            self._grace_until = time.time() + float(self.cfg["entry"].get("post_click_grace", 10.0))
        self.stats["entry_clicks"] += 1
        self._last_click_time = time.time()
        self._last_click = {"template": hit["template"], "x": hit["cx"],
                            "y": hit["cy"], "time": time.time(), "warned": 0.0}

    # ------------------------------------------------------------------
    # 技能
    # ------------------------------------------------------------------
    def _run_skills(self, now: float) -> None:
        """挑一个"已冷却完毕 + 优先级最高"的技能放出去。"""
        # 关键保护：窗口不在前台时按键会打进别的程序（聊天框里全是 e/q/f），直接不放
        if not window.is_foreground(self.hwnd):
            return

        ready = [
            s for s in self.skills
            if s.get("enabled", True) and not s.get("broken") and now >= s.get("next_time", 0.0)
        ]
        if not ready:
            return

        ready.sort(key=lambda s: s.get("priority", 99))
        skill = ready[0]

        hold_ms = int(skill.get("hold_ms", 60))
        key = str(skill.get("key", "")).strip()
        try:
            if self.dry_run:
                self.log.info("[dry-run] 技能「%s」按键 %s", skill.get("name", key), key)
            else:
                inputs.press(key, hold_ms=hold_ms)
        except ValueError as exc:
            skill["broken"] = True
            self.log.error("技能「%s」键位配置有误，已自动停用：%s", skill.get("name", ""), exc)
            return

        # 冷却时间加抖动，避免每次间隔完全一致
        jitter_ratio = float(self.cfg["timing"].get("cooldown_jitter", 0))
        cooldown = float(skill.get("cooldown", 10.0))
        actual = cooldown * (1 + random.uniform(-jitter_ratio, jitter_ratio))
        skill["next_time"] = now + max(0.5, actual)
        skill["count"] = skill.get("count", 0) + 1
        self.stats["skill_presses"] += 1

        # 技能之间加一点随机停顿，别把一秒内的按键塞成一串
        gap_min = float(self.cfg["timing"].get("gap_min", 0.08))
        gap_max = float(self.cfg["timing"].get("gap_max", 0.20))
        if gap_max > gap_min:
            time.sleep(random.uniform(gap_min, gap_max))

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------
    def run(self, stop_event: threading.Event, pause_event: threading.Event | None = None) -> None:
        tick = float(self.cfg["timing"].get("tick_interval", 0.05))
        check_interval = float(self.cfg["entry"].get("check_interval", 0.4))
        click_cooldown = float(self.cfg["entry"].get("click_cooldown", 3.0))
        auto_activate = bool(self.cfg["window"].get("auto_activate", True))
        activate_interval = float(self.cfg["window"].get("activate_check_interval", 1.0))
        corner_failsafe = bool(self.cfg["safety"].get("corner_failsafe", True))
        max_minutes = float(self.cfg["safety"].get("max_session_minutes", 0) or 0)

        self.log.info("引擎启动（dry_run=%s，状态=%s）", self.dry_run, self.state)

        # 起跑前先检查模板文件，缺文件的话入口按钮永远点不到，提前说清楚
        def _tpl_exists(p) -> bool:
            try:
                return os.path.exists(cfg_module.resolve_path(p))
            except ValueError:
                return False        # 越界路径（../ 穿越）按"不存在"处理，不崩引擎

        missing = [
            p for p in self.cfg["entry"].get("templates", [])
            if not _tpl_exists(p)
        ]
        if missing:
            self.log.warning("以下按钮模板不存在，入口按钮将无法识别：%s", "、".join(missing))
            self.log.warning("请在界面「按钮模板」里点『采集』重新采集")

        # 技能自检：全部被禁用时不放技能，提前讲清楚
        active_skills = [s for s in self.skills if s.get("enabled", True)]
        if not active_skills:
            self.log.warning("技能表为空或全部被关闭，本次不会自动释放任何技能")
        else:
            self.log.info("已启用技能：%s",
                          "、".join(f"{s.get('name', s.get('key'))}({s.get('key')})"
                                   for s in active_skills))
        hit = None

        while not stop_event.is_set():
            try:
                now = time.time()

                # 0) 暂停：只挂起动作，不退出程序（F9 切换）
                if pause_event is not None and pause_event.is_set():
                    time.sleep(0.2)
                    continue

                # 1) 超时保护
                if max_minutes > 0 and now - self.stats["started_at"] > max_minutes * 60:
                    self.log.info("已达到最长运行时间 %.0f 分钟，自动停止", max_minutes)
                    break

                # 2) 鼠标甩到左上角 = 急停（模拟"甩鼠标求救"）
                #    必须"先离开角落、再甩回角落"才算触发，避免鼠标本来停在 (0,0) 时误停
                if corner_failsafe:
                    cursor_x, cursor_y = inputs.get_cursor_pos()
                    in_corner = cursor_x <= 2 and cursor_y <= 2
                    if in_corner:
                        if self._corner_armed:
                            if self._corner_since is None:
                                self._corner_since = now
                            elif now - self._corner_since > 0.6:
                                self.log.warning("鼠标甩入屏幕左上角，触发急停")
                                break
                    else:
                        self._corner_armed = True
                        self._corner_since = None

                # 3) 窗口
                if not self._ensure_window():
                    time.sleep(1.0)
                    continue
                if window.is_minimized(self.hwnd):
                    self.log.info("窗口已最小化，尝试恢复")
                    window.activate(self.hwnd)
                    time.sleep(0.5)
                    continue

                # 4) 保活前台（窗口失焦时按键会打到别的程序上）
                if auto_activate and now >= self._next_activate_check:
                    if not window.is_foreground(self.hwnd):
                        ok = window.activate(self.hwnd)
                        if not ok:
                            self.log.debug("窗口置前失败（可能有更高优先级窗口）")
                    self._next_activate_check = now + activate_interval

                # 5) 定时截图找入口按钮（只在游戏处于前台时判断，否则截到的是别的窗口）
                if now >= self._next_entry_check:
                    if not window.is_foreground(self.hwnd):
                        # 尽量自己把游戏切回来；切不回来就只提示，绝不对着别的窗口乱判乱点
                        window.activate(self.hwnd)
                        if not window.is_foreground(self.hwnd):
                            if now >= self._next_window_warn:
                                self._next_window_warn = now + 10
                                self.log.warning("游戏窗口不在前台，暂不识别/不点击（避免误判和误点）。"
                                                 "请切回游戏，或让程序自己切（已尝试）")
                            self._next_entry_check = now + check_interval
                            time.sleep(tick)
                            continue
                    hit = self._detect_entry()
                    self._next_entry_check = now + check_interval
                    if hit and hit["score"] >= float(self.cfg["entry"].get("threshold", 0.85)):
                        self.state = "wait_entry"
                        self._last_entry_seen = now
                    else:
                        if self.state == "wait_entry":
                            self.log.info("入口按钮消失，判定已进入对局，开始放技能")
                        self.state = "in_game"

                # 6) 执行动作
                if self.state == "wait_entry" and hit:
                    if now - self._last_click_time >= click_cooldown:
                        # 点了同位置还是原样 → 说明八成没点中，提示一下（限流）
                        last = self._last_click
                        if (last["template"] == hit["template"]
                                and abs(hit["cx"] - last["x"]) < 60
                                and abs(hit["cy"] - last["y"]) < 45
                                and now - last["time"] > 5
                                and now - last["warned"] > 20):
                            last["warned"] = now
                            self.log.warning("入口按钮点击后仍原样停留，可能没点生效："
                                             "确认游戏窗口在前台、鼠标未被占用；必要时重新采集模板")
                        self._click_entry(hit)
                elif self.state == "in_game" and now >= self._grace_until:
                    self._run_skills(now)
                    # 长时间找不到入口按钮 -> 提示模板可能有问题
                    if (now - self._last_entry_seen > 25
                            and self.stats["entry_clicks"] == 0
                            and now - self.stats["started_at"] > 25):
                        self.log.warning("已 25 秒未识别到入口按钮，且一次都没点到："
                                        "请用 tools/collect_template.py 重新采集按钮模板，或调低 entry.threshold")

                # 7) 心跳日志
                if now >= self._next_heartbeat:
                    self._next_heartbeat = now + 30
                    detail = "，".join(
                        f"{s.get('name', s.get('key'))}={s.get('count', 0)}次" for s in self.skills
                    )
                    self.log.info("[心跳] 状态=%s 入口点击=%d 技能总计=%d 最高匹配=%.3f %s",
                                  "等待入口" if self.state == "wait_entry" else "对局中",
                                  self.stats["entry_clicks"], self.stats["skill_presses"],
                                  self.stats["best_score"], detail)

                time.sleep(tick)

            except KeyboardInterrupt:
                break
            except Exception as exc:  # 单次异常不能把整局打断
                self.log.exception("主循环异常：%s", exc)
                time.sleep(0.5)

        inputs.release_all()
        self.log.info("引擎已停止：入口点击 %d 次，技能 %d 次，运行 %.1f 分钟",
                      self.stats["entry_clicks"], self.stats["skill_presses"],
                      (time.time() - self.stats["started_at"]) / 60)
        self.grabber.close()
