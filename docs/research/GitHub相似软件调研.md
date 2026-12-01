# GitHub 相似软件调研（v1 + v2 汇总）

> 文档信息｜状态：调研快照｜适用版本：v1.5 / v1.6.3 依据｜最后核对：2026-12-01
> **AI 导航**：两次调研的合并快照，结论均已落地。只看「结论 / 已落地 / 仍未做 / 不抄」四节即可，逐个拆解细节已删（要再看去查对应仓库）。

## 一、一句话结论

- **v1（连点器时代）**：v1.4 核心架构（只点不移、节拍调速、1ms 计时、独立钩子线程、停止必松键）已对齐主流水准，缺的是「用户天天会按的体验开关」。
- **v2（框架时代）**：v1.6.2 底层（PrintWindow 抓图、1ms 节拍、前台守卫、finally 松键、原子写、覆盖率门禁）不比成熟框架差，**差的是「识别失败之后」的设计**——模板抗变化、流程表达「等不到怎么办」、失败留证据。

## 二、项目总览

| 项目 | 星 | 语言 | 最值得抄的一点 |
|---|---:|---|---|
| better-genshin-impact | 18.5k | C# | YOLO 目标检测、战斗策略独立脚本仓库 |
| KeymouseGo | 10.7k | Python | 事件列表 + 相对坐标 + 可手改 JSON + CLI |
| Airtest | 9.7k | Python | 以图找人 `touch(Template)`、断言、HTML 报告 |
| MaaFramework | 5.3k | C++ | Pipeline 协议：roi/box/target 三段、next 顺序探测、green_mask、order_by |
| Smart-AutoClicker | 3.8k | Kotlin | 触发器模型（图像/计时器/计数器驱动） |
| SikuliX1 | 3.3k | Java | 等出现/等消失/相似度/目标偏移 |
| Blur-AutoClicker | 2.1k | TS+Rust | 1ms 定时器 + 占空比 + 批量 SendInput |
| MouseClickTool | 1.5k | C# | 极简、配置不写注册表、极简 DSL |
| LixAssistantLimbusCompany | 1.3k | Python | 单机小工具靠「任务清单 + 日志面板」不靠功能多 |
| ok-script | 876 | Python | 模板按分辨率自动缩放、COCO 标注、OCR/YOLO 可插拔、MCP 观察屏幕 |
| PyMacroRecord | 635 | Python | 回放速度/循环间隔/定时/播完关机 |
| MaaPipelineEditor | 436 | TS | 流程可视化 + 单节点调试 |
| TrustNTE | 154 | C# | YOLO 视觉、全分辨率靠模型不靠模板 |
| AutoClicker | 112 | Python | ghost click（后台点击，有边界） |
| ok-wuthering-waves | — | Python | 失败即停 + 存错误截图、排错清单 |

## 三、已落地的启发（对照现状）

- 坐标归一化（KeymouseGo）、连点上限（Blur）→ 已落地 v1.5.0。
- 点击偏移、多分支、失败截图（Airtest/SikuliX/ok-ww）→ 已落地 v1.6.3。
- 窗口选择器、ScreenCanvas、HUD（综合）→ 已落地 v1.5~v1.6。

## 四、仍未做 / 明确不抄

- **仍未做**（见 `../当前状态.md` §6）：`wait_vanish` 等图消失、`green_mask`（需切 `TM_CCORR_NORMED` + 另定阈值）、模板统一 720p 基准、多目标取第 N 个（`order_by`/`index`）、FeatureMatch 兜底识别器、运行报告、滚轮连滚。
- **明确不抄**：ghost click（raw input 游戏无效 + 反作弊风险）、批量 SendInput 冲 500+CPS、YOLO/深度学习（安装包从 70MB 涨到几百 MB）、Java/OpenCV 重框架、完整 Pipeline 节点图编辑器（单人用不上）、后台静默运行（raw input 游戏无效）、资源包/众包模板分发、OCR 全量接入、云端/多设备/UI 树注入。

## 五、参考链接

MaaFramework（maafw.com）/ ok-script / ok-wuthering-waves / better-genshin-impact / MaaPipelineEditor / TrustNTE / LixAssistantLimbusCompany / KeymouseGo / Blur-AutoClicker / PyMacroRecord / MouseClickTool / AutoClicker / Smart-AutoClicker / Airtest / SikuliX（GitHub 同名仓库）。
