# 游戏助手

Windows 桌面小工具：自动开局、连点连摁、键鼠宏录制回放、图色脚本，全部带图形界面可视化操作。

> 通用版目标：**不绑游戏、不绑分辨率、不绑 DPI**。换台电脑、换个窗口，选一下就能跑。

![界面预览](界面预览.png)

---

## 功能

| 模块 | 能干什么 |
| --- | --- |
| 智能挂机 | 自动点「开始 / 再来一局」→ 进对局自动按技能 → 结束自动下一局 |
| 连点连摁 | 连点 / 连摁 / 长按三种手感，只点不移鼠标，右侧鼠标你随便动 |
| 宏录制 | F10 录键盘鼠标 → F11 回放，坐标存客户区相对值，换分辨率自动等比缩放 |
| 图色脚本 | 找图 / 找色 / 点击 / 按键 / 等待 / 条件跳转，列表式编辑 + 画面可视化框选 |
| 设置 | 输入、录制、运行、快捷键，全部可视化 |

## 亮点（v1.6.1）

- **所有按键输入都能录制**：脚本里的按键步骤、按键序列、挂机的技能键，点一下框、按一下物理键就填好，不用记键名，组合键也认；
- **图色脚本 F8 一键启停**：游戏里直接按 `F8` 起停当前脚本，不用切回窗口；
- **脚本可导入导出**：脚本页「导入 / 导出」，`.json` 脚本能跨机器搬；
- **画面上取点框区域**：图色脚本页有一块实时画面，识别区域直接在图上拖框，已有的框还能拖着微调；
- **坐标归一化**：宏按等比缩放 + 居中留边换算，模板按客户区尺寸自动换匹配尺度，换分辨率不再越点越偏；
- **不会卡键**：停止 / 急停 / 切前台失败都会自动松开所有鼠标键盘，F12 随时急停。

## 快速开始

1. 双击 `游戏助手.exe`（或用源码跑，见下）；
2. 顶栏「窗口」选你要操作的那个窗口；
3. 左边选功能页，按界面提示操作。

详细说明见 [使用说明.md](docs/使用说明.md)。

## 从源码运行

```bat
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
python app.py
```

依赖：Python 3.10+（实测 3.13.1）、customtkinter、opencv-python、mss、pywin32、keyboard、pillow。

## 打包

```bat
python -m PyInstaller --noconfirm --onefile --noconsole --name "游戏助手" ^
  --manifest "build\app.manifest" --collect-all customtkinter ^
  --distpath . --workpath build --specpath build app.py
```

打包前先关掉正在运行的 `游戏助手.exe`，否则会报 `PermissionError`。也可以直接双击 `打包.bat`。

## 测试

```bat
pip install -r requirements-dev.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
python -m pytest tests/ -q
```

覆盖率（`vision` / `config` 是硬门禁，低于 80% 直接失败）：

```bat
python -m pytest tests/ --cov=modules.vision --cov=modules.config --cov-branch --cov-fail-under=80
```

几条写测试时踩过的坑，改测试前先看一眼：

- **别拿纯色图当模板**：`TM_CCOEFF_NORMED` 在零方差下会退化，分数是随机的 0.4~0.6。合成测试图要带渐变或纹理。
- **别真发键鼠**：`tests/conftest.py` 的 `fake_inputs` 会把 `modules.inputs` 的发送函数全换成记录器，测试顺便断言"打了什么"。
- **别碰项目根的 `config.json`**：`tmp_config` 会把 `GAMEAUTO_CONFIG` 指到临时目录。
- `logs/_test_*.py` 是历史自检脚本，**永远 exit 0**，不算测试资产，CI 只认 `tests/`。

## 文档

- [使用说明.md](docs/使用说明.md) —— 完整使用手册（含每个版本的变化）
- [v1.6.2_改造说明.md](docs/v1.6.2_改造说明.md) —— 步骤拖动排序的实现、坑清单、验证方式（AI 查询入口）
- [v1.6_整改进度.md](docs/v1.6_整改进度.md) —— 工程化整改做到哪了、验收数据、还剩什么
- [v1.6_方案_通用可视化.md](docs/v1.6_方案_通用可视化.md) —— 通用 + 可视化的整体设计与排期
- [v1.5.0_交付说明.md](docs/v1.5.0_交付说明.md) —— v1.5.0 改了什么
- [设计方案_宏与图色.md](docs/设计方案_宏与图色.md) —— 宏与图色脚本的技术设计
- [GitHub相似软件调研_2026-11-30.md](docs/GitHub相似软件调研_2026-11-30.md) —— 同类开源项目拆解

## 目录结构

```
game_auto/
├── app.py                 # 界面主程序（CustomTkinter）
├── main.py                # 命令行版入口
├── modules/
│   ├── engine.py          # 智能挂机引擎
│   ├── clicker.py         # 连点 / 连摁 / 长按
│   ├── macro.py           # 宏录制与回放
│   ├── script.py          # 图色脚本引擎
│   ├── vision.py          # 截图 + 模板匹配 + 窗口抓图
│   ├── ui_canvas.py       # 画面组件（图上取点、拖框）
│   ├── ui_capture.py      # 全屏框选工具
│   ├── inputs.py          # 鼠标键盘注入
│   ├── window.py          # 窗口查找与坐标换算
│   ├── mouse_hotkey.py    # 鼠标侧键热键
│   └── config.py          # 配置读写
├── templates/             # 找图模板
├── scripts/               # 图色脚本
├── docs/                  # 各版改造说明、设计方案、调研笔记（.md）
├── tests/                 # 单元/集成测试（pytest）
├── build/app.manifest     # DPI 感知清单（打包用）
└── .github/workflows/     # CI：推上去自动跑测试 + 覆盖率门禁
```

## 注意

- 只用于自己电脑上的单机辅助，别拿去干违反游戏用户协议的事；
- 独占全屏（DirectX 全屏）抓不到画面，用窗口化或无边框窗口；
- 连点、宏回放、图色脚本共用鼠标键盘，同一时间只开一个。

## License

个人自用项目，未指定开源协议。
