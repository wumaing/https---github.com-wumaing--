# -*- coding: utf-8 -*-
"""
程序入口。

用法（在项目目录下执行）：
    python main.py                       # 正式运行（F9 暂停/继续，F10 紧急停止）
    python main.py --dry-run             # 演练模式：只打印"要点哪、要按什么"，不真的操作
    python main.py --list-windows        # 列出当前所有窗口标题，用来填 config.json
    python main.py --capture shot.png    # 截一张游戏窗口客户区图，方便确认有没有黑屏
    python main.py --test-entry          # 只测入口按钮识别，打印匹配分数（调阈值用）
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PROJECT_DIR)

from modules import config as cfg_module
from modules import vision, window


def setup_logging() -> None:
    """控制台只显示 INFO，文件里记录 DEBUG（含每次技能的详细按键）。"""
    log_dir = os.path.join(PROJECT_DIR, "logs")
    os.makedirs(log_dir, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.handlers.clear()

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)

    file_handler = logging.FileHandler(os.path.join(log_dir, "run.log"), encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)

    root.addHandler(console)
    root.addHandler(file_handler)


def cmd_list_windows() -> None:
    items = window.list_windows()
    print(f"共 {len(items)} 个可见窗口：\n")
    print(f"{'标题':<50}{'尺寸':<14}{'句柄'}")
    print("-" * 78)
    for item in items:
        width, height = item["size"]
        print(f"{item['title'][:48]:<50}{width}x{height:<9}{item['hwnd']}")
    print("\n把想要的标题（或其中一段）填到 config.json 的 window.title_keyword")


def cmd_capture(cfg: dict, out_path: str) -> None:
    hwnd = window.resolve_window(cfg["window"].get("title_keyword", ""))
    if not hwnd:
        print("没有找到目标窗口，请先切到游戏窗口再执行")
        return
    bbox = window.client_bbox_screen(hwnd)
    grabber = vision.ScreenGrabber()
    image = grabber.grab(bbox)
    grabber.close()
    ok = vision.imwrite_unicode(out_path, image)
    print(f"窗口：{window.win32gui.GetWindowText(hwnd)}")
    print(f"客户区位置：{bbox}  截图尺寸：{image.shape[1]}x{image.shape[0]}")
    print("已保存：" + out_path if ok else "保存失败")


def cmd_test_entry(cfg: dict, duration: float = 6.0) -> None:
    """连续识别几秒，把每个模板的最高分打出来，用来判断阈值该调多少。"""
    hwnd = window.resolve_window(cfg["window"].get("title_keyword", ""))
    if not hwnd:
        print("没有找到目标窗口，请先切到游戏窗口再执行")
        return
    bbox = window.client_bbox_screen(hwnd)
    grabber = vision.ScreenGrabber()
    cache = vision.TemplateCache()
    threshold = float(cfg["entry"].get("threshold", 0.85))
    scales = tuple(cfg["entry"].get("scales") or (1.0,))
    region = cfg["entry"].get("search_region")

    print(f"开始识别 {duration:.0f} 秒，阈值 = {threshold} ...")
    end_at = time.time() + duration
    best_by_tpl: dict[str, float] = {}
    while time.time() < end_at:
        screen = grabber.grab(bbox)
        area, ox, oy = vision.crop_region(screen, region)
        for path in cfg["entry"].get("templates", []):
            tpl = cache.get(path)
            if tpl is None:
                print(f"  [缺失] 模板不存在：{path}")
                continue
            found = vision.find_best(area, tpl, threshold=threshold, scales=scales)
            if not found:
                continue
            score = found[4]
            best_by_tpl[path] = max(best_by_tpl.get(path, 0.0), score)
            flag = "命中" if score >= threshold else "未达阈值"
            print(f"  {os.path.basename(path):<18} 分数={score:.3f} 位置=({found[0] + ox},{found[1] + oy}) {flag}")
        time.sleep(0.5)

    grabber.close()
    print("\n本次最高分：")
    for path, score in best_by_tpl.items():
        print(f"  {os.path.basename(path):<18}{score:.3f}")
    print("建议：最高分 ≥ 0.90 说明模板很干净；0.85~0.90 可以跑；低于 0.85 建议重新采集模板。")


def cmd_run(cfg: dict, dry_run: bool) -> None:
    from modules.engine import GameAutoEngine

    # keyboard 只用来注册全局热键；注册失败就退化成 Ctrl+C 停止
    try:
        import keyboard
    except Exception:  # pragma: no cover
        keyboard = None

    engine = GameAutoEngine(cfg, dry_run=dry_run)
    stop_event = threading.Event()
    pause_event = threading.Event()

    def toggle_pause():
        if pause_event.is_set():
            pause_event.clear()
            print("[F9] 继续运行")
        else:
            pause_event.set()
            print("[F9] 已暂停（再按 F9 继续，F10 停止）")

    def force_stop():
        pause_event.clear()
        stop_event.set()
        print("[F10] 紧急停止")

    if keyboard is not None:
        try:
            keyboard.add_hotkey(cfg["safety"].get("toggle_key", "f9"), toggle_pause)
            keyboard.add_hotkey(cfg["safety"].get("stop_key", "f10"), force_stop)
            print(f"热键已注册：{cfg['safety'].get('toggle_key', 'f9').upper()} 暂停/继续，"
                  f"{cfg['safety'].get('stop_key', 'f10').upper()} 急停")
        except Exception as exc:
            print(f"热键注册失败（{exc}），请用 Ctrl+C 停止")
    else:
        print("未安装 keyboard 库，无法用全局热键，请用 Ctrl+C 停止")

    print("提示：鼠标甩到屏幕左上角也会触发急停")
    if dry_run:
        print("当前为演练模式：不会真的点击和按键，只打印动作\n")

    try:
        engine.run(stop_event, pause_event)
    except KeyboardInterrupt:
        stop_event.set()
        print("\n收到 Ctrl+C，已停止")


def main() -> None:
    parser = argparse.ArgumentParser(description="自动点击开始 + 自动放技能")
    parser.add_argument("--config", default=cfg_module.DEFAULT_CONFIG_PATH, help="配置文件路径")
    parser.add_argument("--list-windows", action="store_true", help="列出所有可见窗口")
    parser.add_argument("--capture", metavar="PATH", help="截图游戏客户区并保存")
    parser.add_argument("--test-entry", action="store_true", help="只测试入口按钮识别")
    parser.add_argument("--dry-run", action="store_true", help="演练模式，不真实操作")
    args = parser.parse_args()

    setup_logging()
    cfg = cfg_module.load(args.config)

    if args.list_windows:
        cmd_list_windows()
    elif args.capture:
        cmd_capture(cfg, args.capture)
    elif args.test_entry:
        cmd_test_entry(cfg)
    else:
        cmd_run(cfg, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
