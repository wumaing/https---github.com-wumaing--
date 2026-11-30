# -*- coding: utf-8 -*-
"""
入口按钮模板采集工具（F8 采集功能的命令行版）。

用法：
    python tools/collect_template.py --name start_btn     # 采集"开始游戏"按钮
    python tools/collect_template.py --name replay_btn    # 采集结算页"再来一次"按钮

流程：
1. 截取游戏窗口客户区；
2. 弹出预览窗口，用鼠标框选按钮（框大一点，带上按钮边缘的文字更好识别）；
3. 回车确认 / 按 c 取消；
4. 自动保存到 templates/xxx.png，并立刻用同一张截图验证匹配分数。
"""
from __future__ import annotations

import argparse
import os
import sys

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_DIR)

import cv2

from modules import config as cfg_module
from modules import vision, window


def main() -> None:
    parser = argparse.ArgumentParser(description="采集按钮模板")
    parser.add_argument("--name", required=True, help="模板文件名（不含扩展名），如 start_btn")
    parser.add_argument("--config", default=cfg_module.DEFAULT_CONFIG_PATH)
    parser.add_argument("--image", help="从已有截图裁剪（默认现场截图）")
    args = parser.parse_args()

    cfg = cfg_module.load(args.config)

    if args.image:
        screen = vision.imread_unicode(args.image)
        if screen is None:
            print(f"读不到图片：{args.image}")
            return
        source_desc = args.image
    else:
        hwnd = window.resolve_window(cfg["window"].get("title_keyword", ""))
        if not hwnd:
            print("没有找到目标窗口：请先把游戏窗口切到前台，或在 config.json 填 window.title_keyword")
            return
        grabber = vision.ScreenGrabber()
        screen = grabber.grab(window.client_bbox_screen(hwnd))
        grabber.close()
        source_desc = window.win32gui.GetWindowText(hwnd)

    height, width = screen.shape[:2]
    # 大屏幕要缩到一个能完整显示的尺寸，否则选不中边缘
    max_w, max_h = 1400, 820
    scale = min(1.0, max_w / width, max_h / height)
    preview = cv2.resize(screen, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else screen.copy()

    print(f"截图来源：{source_desc}  尺寸：{width}x{height}  预览缩放：{scale:.2f}")
    print("请用鼠标框选按钮区域，回车确认，c 取消")
    box = cv2.selectROI("select button (ENTER=ok, c=cancel)", preview, showCrosshair=True, fromCenter=False)
    cv2.destroyAllWindows()
    x, y, w, h = [int(v) for v in box]

    if w <= 2 or h <= 2:
        print("已取消，未保存")
        return

    # 预览坐标换算回原图坐标
    x1, y1 = int(x / scale), int(y / scale)
    x2, y2 = int((x + w) / scale), int((y + h) / scale)
    crop = screen[y1:y2, x1:x2]
    if crop.size == 0:
        print("裁剪结果为空，重新采集")
        return

    out_path = os.path.join(PROJECT_DIR, "templates", f"{args.name}.png")
    if not vision.imwrite_unicode(out_path, crop):
        print("保存失败：" + out_path)
        return
    print(f"已保存：{out_path}  尺寸：{crop.shape[1]}x{crop.shape[0]}")

    # 自检：用刚保存的模板在同一张截图上匹配一次
    found = vision.find_best(screen, crop, threshold=0.0, scales=(1.0,))
    if found:
        print(f"自检匹配分数：{found[4]:.3f}（越接近 1 越好，建议 ≥0.90）")
    if crop.shape[0] < 20 or crop.shape[1] < 40:
        print("提示：模板偏小，容易误匹配。建议框选时把按钮文字和边框一起带上。")
    print("别忘了把模板路径写进 config.json 的 entry.templates 列表。")


if __name__ == "__main__":
    main()
