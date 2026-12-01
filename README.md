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
| 图色脚本 | 找图 / 找色 / 点击 / 按键 / 等待 / 条件跳转 / 无条件跳转 / 多分支，列表式编辑 + 画面可视化框选 |
| 设置 | 输入、录制、运行、快捷键，全部可视化 |

## 亮点（v1.6.5）

- **所有按键输入都能录制**：脚本里的按键步骤、按键序列、挂机的技能键，点一下框、按一下物理键就填好，不用记键名，组合键也认；
- **图色脚本 F8 一键启停**：游戏里直接按 `F8` 起停当前脚本，不用切回窗口；
- **脚本可导入导出**：脚本页「导入 / 导出」，`.json` 脚本能跨机器搬；
- **画面上取点框区域**：图色脚本页有一块实时画面，识别区域直接在图上拖框，已有的框还能拖着微调；
- **坐标归一化**：宏按等比缩放 + 居中留边换算，模板按客户区尺寸自动换匹配尺度，换分辨率不再越点越偏；
- **不会卡键**：停止 / 急停 / 切前台失败都会自动松开所有鼠标键盘，F12 随时急停；
- **（v1.6.5）拖动只提示落点**：按住任意步骤行移动 4px 就开始拖，但拖动过程中列表一动不动——没有跟手浮层、不留空位、不重排，只有一条 3px 青色插入线在行间缝隙里跳，松开才真正插入；靠边自动滚动，拖出列表可取消；
- **（v1.6.5）界面不再卡顿**：状态刷新改成「脏检查 + 可调间隔」，数值没变不重绘，轮询间隔可在设置页调（默认 200ms），挂机/连点跑起来界面照样顺滑；
- **（v1.6.5）点 × 想关还是想最小化由你定**：设置页「性能 / 界面」里选，默认真正退出；选「最小化到任务栏」后点 × 只收到任务栏，后台继续运行，点任务栏图标即恢复；
- **（v1.6.3）点击能调点了**：命中框里想点哪一点，用锚点 + 百分比/像素偏移，默认仍是框中心，老脚本不用改；
- **（v1.6.3）多分支步骤**：一次探测多个候选（结算 / 胜利 / 跳过），谁先命中就跳谁，全没中走 else；
- **（v1.6.3）失败留现场**：步骤失败自动存截图 + 当时的分数／阈值／ROI 到 `logs/fail/`，界面一键打开；
- **（v1.6.4）脚本存哪了一眼能看到**：「查看路径」显示当前脚本的真实保存位置，可一键复制完整路径；
- **（v1.6.4）跳转越界会喊**：无条件跳转的目标不存在时不跳转并记警告，参数面板当场标红。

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

依赖：Python 3.10+（实测 3.13.1）、customtkinter、opencv-python、mss、pywin32、keyboard、pillow。依赖已精确 pin，安全说明见 [SECURITY.md](SECURITY.md)。

## 打包

```bat
:: 注意 --manifest 必须写绝对路径：--specpath build 会让相对路径变成 build\build\app.manifest
python -m PyInstaller --noconfirm --onefile --noconsole --name "游戏助手" ^
  --manifest "%CD%\build\app.manifest" --collect-all customtkinter ^
  --distpath . --workpath build --specpath build app.py
```

打包前先关掉正在运行的 `游戏助手.exe`，否则会报 `PermissionError`。也可以直接双击 `打包.bat`。

## 测试

```bat
pip install -r requirements-dev.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
python -m pytest tests/ -q
```

覆盖率（与 CI 一致：全模块 + 分支，低于 50% 直接失败；Tk 界面文件已在 `.coveragerc` 里 omit）：

```bat
python -m pytest tests/ --cov=modules --cov-branch --cov-fail-under=50
```

几条写测试时踩过的坑，改测试前先看一眼：

- **别拿纯色图当模板**：`TM_CCOEFF_NORMED` 在零方差下会退化，分数是随机的 0.4~0.6。合成测试图要带渐变或纹理。
- **别真发键鼠**：`tests/conftest.py` 的 `fake_inputs` 会把 `modules.inputs` 的发送函数全换成记录器，测试顺便断言"打了什么"。
- **别碰项目根的 `config.json`**：`tmp_config` 会把 `GAMEAUTO_CONFIG` 指到临时目录。
- `logs/_test_*.py` 是历史自检脚本，**永远 exit 0**，不算测试资产，CI 只认 `tests/`。

## 文档

完整索引见 [docs/README.md](docs/README.md)，**先读 [docs/当前状态.md](docs/当前状态.md)**（现行为、常量、命令、坑的唯一事实源）。常用的几份：

- [docs/当前状态.md](docs/当前状态.md) —— 动手前必读：模块地图、9 种步骤、关键常量、测试/打包命令、已知坑
- [使用说明.md](docs/使用说明.md) —— 完整使用手册（含每个版本的变化）
- 版本记录（`docs/releases/`）
  - [v1.6.5_改造说明.md](docs/releases/v1.6.5_改造说明.md) —— 拖动只提示落点 + 界面卡顿优化 + 关闭/最小化
  - [v1.6.4_改造说明.md](docs/releases/v1.6.4_改造说明.md) —— 查看保存路径 / 跳转越界告警 / 拖动排序重做
  - [v1.6.3_改造说明.md](docs/releases/v1.6.3_改造说明.md) —— 点击偏移 / 多分支 / 失败截图
  - [v1.6.2_改造说明.md](docs/releases/v1.6.2_改造说明.md) —— 步骤拖动排序初版、插入线的坑
  - [v1.5.0_交付说明.md](docs/releases/v1.5.0_交付说明.md) —— v1.5.0 改了什么
  - [v1.4_连点器与录制改造说明.md](docs/releases/v1.4_连点器与录制改造说明.md) —— 连点器 / 热键录制 / 长按三态 / 图片可视化
- 方案与进度（`docs/plans/`）
  - [方案与整改进度.md](docs/plans/方案与整改进度.md) —— v1.5 / v1.6 方案与整改进度汇总
- 设计与调研
  - [设计方案_宏与图色.md](docs/design/设计方案_宏与图色.md) —— 宏与图色脚本的技术设计
  - [GitHub相似软件调研.md](docs/research/GitHub相似软件调研.md) —— 同类开源框架拆解（两次调研合并）
- 质量与安全（`docs/qa/`）
  - [安全与集成修复.md](docs/qa/安全与集成修复.md) —— 10 项修复任务书 + 交付闭环证据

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
├── docs/                  # 文档：使用说明 + releases / plans / design / research / qa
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
