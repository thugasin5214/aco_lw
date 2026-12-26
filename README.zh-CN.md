# aco_lw · 轻量本地视频 Agent

English: [README.md](README.md)

确定性编排器驱动本机 ComfyUI（FLUX.2 出图、FreeVideo / MiniMax H3 出视频）。本地 LLM（LM Studio，或用于 LM Studio 无法做提示缓存的模型的 MLX 服务）是可选的规划器，按需唤醒。候选在 Web 控制台或 Telegram 上审阅；所有内容按项目组织，每个项目有多个会话、共享的项目记忆和版本化的基准包。

- 运维：[`docs/runbook.zh-CN.md`](docs/runbook.zh-CN.md)

## 快速开始

```sh
uv sync
cp config.example.toml config.toml        # 可选：Telegram token、语言（language = "zh"）、端口
uv run va daemon                          # Worker + 规划器 + Telegram + 控制台
open http://127.0.0.1:8790                # 控制台（默认英文，顶栏 EN / 中文 切换）
```

当前要求：Apple Silicon Mac、运行中的 ComfyUI（含模板所需模型），以及可选的 LM Studio。一行命令安装 + 配置向导在阶段 5 提供。

## 结构

| 层 | 作用 |
|---|---|
| 编排器 | 唯一有副作用的组件：校验、内存门控、提交、轮询、收集、释放、崩溃安全的恢复 |
| Studio | 项目 → 轮次 → 任务；审阅决定（通过 / 重做 / 微调 / 打回 / 更改审阅结果）；基准包 |
| 规划器（可选） | 把自然语言翻译成经校验的参数；会话、项目记忆、对提示缓存友好的上下文 |
| 渠道 | Web 控制台与 Telegram 共用同一套操作 |

## 命令行

```sh
uv run va templates                                  # 模板、档位（✓ 已实测）、参数
uv run va round flux2-t2i -n 4 -p prompt="..."       # 排队一轮（由 daemon 执行）
uv run va status [任务ID] · va project list|new|use|done · va pack · va mode
uv run va recover · va release
uv run pytest · uv run ruff check
```

运行数据（SQLite、每任务 manifest 与产物、基准包、上传的参考图）在 `data/`，不进 git。

文档准备：[受限文件操作、下载、时钟与 PDF 工具](docs/document-tools.md)。

## Tab 插件与保险助手

[插件安装与激活](docs/tab-plugins.md) · [独立安省保险 Agent](packages/insurance-agent/README.md)。真实报价通过辅助式渠道获取，并显示各保险公司的市场覆盖率；可选浏览器代填，每一步都需批准。资料输入支持文字、图片和 PDF。启用保险标签时 ACO 会自动启动它的服务。

**美签助手**（[插件包](packages/us-visa-agent/README.md)）：在加拿大申请美签的本机助手。它保存 DS-160 准备资料、生成面谈材料清单，并在 AIS（`ais.usvisa-info.com/en-ca`）刷更早的面谈日期，默认多伦多。启用「美签助手」标签会启动它的服务（端口 8792），AIS 账号在该页面填写。aco 的本地 agent 用 `visa_*` 工具和 skill `us-visa` 帮你准备申请。聊天 / Telegram 可用：`/visa`、`/visa check`、`/visa on|off`、`/visa window 起 [止]`、`/visa facility 城市`、`/visa book 日期 [时间]`。发现更早的位置会推送消息，附“改约”按钮。改约会取消现有预约，所以每次都要确认，bypass 下也一样。申请资料只能留在本机，见下方数据保护。

## 数据保护

Orchestrator 在执行可能把数据发到外部的工具调用（web_fetch、MCP、委派、联网命令）前会做检查：密钥和受保护路径直接拦截，个人信息和从本机数据读出的内容需要你批准。配置在 `policies.yaml` 的 `data_guard`，也可以接自己的 hook 命令。美签申请资料只能留在本机：读过它的对话只用本地 LLM（不走在线模型、在线回退或在线 agent），在线 agent 读不到它，外发调用里出现其中内容一律拦截。详见 [数据保护](docs/data-guard.md)。
