<div align="center">
  <img src="webui/public/brand/fleetops_logo.png" alt="FleetOps Agent" width="300" />

  # FleetOps Agent

  ### 让 AI 不只是回答问题，而是在你的控制下，把本地与服务器上的工作真正做完。

  <p>
    <img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?logo=python&logoColor=white" alt="Python 3.13+" />
    <img src="https://img.shields.io/badge/React-TypeScript-61DAFB?logo=react&logoColor=20232A" alt="React and TypeScript" />
    <img src="https://img.shields.io/badge/Runtime-LLM%20Tool%20Calling-10A37F?logo=openai&logoColor=white" alt="LLM tool calling" />
    <img src="https://img.shields.io/badge/Storage-SQLite-003B57?logo=sqlite&logoColor=white" alt="SQLite" />
    <img src="https://img.shields.io/badge/Platform-Windows%20First-0078D4?logo=windows&logoColor=white" alt="Windows first" />
  </p>

  <p>
    <strong>对话式编码</strong> · <strong>受控命令执行</strong> · <strong>多机 SSH/SFTP</strong> · <strong>持久会话</strong> · <strong>知识库 RAG</strong> · <strong>可审计证据</strong>
  </p>
</div>

<p align="center">
  <img src="webui/e2e/fleetops.spec.ts-snapshots/desktop-1440x900-win32.png" alt="FleetOps Agent WebUI" width="900" />
</p>

> [!IMPORTANT]
> FleetOps Agent 仍处于积极开发阶段，适合本地单用户、受信任工作区与可控机器范围。它不是托管 SaaS，也不应在未经审查的生产环境中直接启用全自动执行。

## 一句话介绍

**FleetOps Agent 是面向开发与运维的本地优先 AI 执行中枢。** 它把自然语言、代码工作区、命令行、文件、知识库与远程 Linux 主机放进同一个可恢复任务里；更重要的是，它不会把“模型说要做什么”直接等同于“系统就去做什么”。

想象一下：你面对的不是一个只会给出命令建议的聊天窗口，而是一位能读项目、查资料、写补丁、跑验证、协调服务器，同时在每一次有副作用的动作前清楚说明“准备改什么、在哪改、怎么验证”的 AI 工程搭档。这就是 FleetOps 想做的事。

## 为什么是 FleetOps

大多数 AI 工具擅长生成答案；FleetOps 更关注将一次任务收束为**可以追溯的结果**。

| 你真正需要的 | FleetOps 的回答 |
| --- | --- |
| “帮我修一下，但别碰无关文件。” | 将工作区和文件范围纳入受控操作，并以真实 diff 与验证结果交付。 |
| “查三台机器到底哪里出问题了。” | 在同一任务中组织 SSH/SFTP、机器范围、证据和后续动作，而不是把上下文拆成多个聊天窗口。 |
| “能自动化，但我得知道它准备做什么。” | 默认把副作用冻结为精确的 `PreparedAction`，批准后执行同一份对象。 |
| “上次没做完，重新打开还能接上吗？” | Session、消息、工具调用、审批和用量持久化到 SQLite，可恢复继续。 |
| “别把密钥和原始大输出塞进聊天记录。” | 凭据在执行边界解析；输出经脱敏、Artifact、Evidence 与 Audit 分层保存。 |

## 产品亮点

### 🧭 一个任务，贯通本地与远端

从分析代码、修改文件、执行测试，到通过 SSH/SFTP 操作选定 Linux 主机，全部在同一条 Agent Loop 中完成。无需为“代码助手”“终端助手”“服务器助手”反复复制上下文。

### 🛡️ 先冻结动作，再允许执行

默认模式中，有副作用的操作先经过校验与策略治理，成为不可变的 `PreparedAction`。用户审批的是具体命令、目标、文件范围和验证方式；任何实质变化都会让旧审批失效，避免“看的是 A，执行的是 B”。

### 🧠 会记住，也会分辨什么可信

持久 Session 支持跨进程恢复；项目知识库提供混合检索；历史事件记忆与实时事实、版本化知识分层处理。模型摘要不能覆盖原始事实，证据、来源和时间关联始终保留。

### 🔎 结论要有证据，行动要可复盘

工具输出、文件 diff、验证事实、审计记录和完整 Artifact 各司其职。FleetOps 不把一次“工具成功”偷换成“用户目标已经完成”，而是将验证结果带回任务循环。

### 🧩 模型可替换，能力可扩展

通过 OpenAI-compatible Chat Completions 接入具备原生 Tool Calling 的模型；能力以显式 allowlist 注册，配置、工具生命周期和策略检查保持可审查、可测试。

### 💻 为真实工作流而生的双入口

提供本地浏览器 WebUI 与交互式 CLI。前端可使用 Vite 开发服务器或 Electron 开发壳；生产 Web bundle 随 Python 包发布。本机绑定设计避免把控制面意外暴露到公网。

## 核心能力地图

```mermaid
flowchart LR
    U["💬 自然语言任务"] --> S["🗂️ 持久 Session"]
    S --> A["🧠 FleetOps Agent"]
    A --> L["🤖 LLM / Tool Calling"]
    A --> R["🧩 显式 Tool Registry"]
    R --> G["🛡️ ToolRuntime 治理"]
    G --> W["📁 本地工作区"]
    G --> C["⌨️ 受控命令"]
    G --> K["📚 知识库 / Web"]
    G --> H["🌐 SSH / SFTP 主机"]
    G --> E["🔍 Artifact / Evidence / Audit"]
    E --> S
```

## 关键技术栈

| 层级 | 技术与职责 |
| --- | --- |
| 🧠 Agent Runtime | Python 3.13、Pydantic、OpenAI-compatible Tool Calling、受控 Agent Loop |
| 🖥️ 产品界面 | React、TypeScript、Vite、Tailwind CSS、Electron 开发壳 |
| 🔐 执行与治理 | PreparedAction、Policy、作用域、审批、预算、脱敏与审计 |
| 🌐 外部连接 | AsyncSSH、SSH/SFTP、本地进程、公共 Web 内容获取 |
| 📚 知识能力 | LlamaIndex、向量 + 词法混合检索、RRF 融合、项目级知识库 |
| 💾 持久化 | SQLite、会话恢复、Artifact、Evidence、运行轨迹 |
| ✅ 工程质量 | Pytest、import-linter、Playwright、Docker 多节点演示环境 |

## 快速开始

### 运行环境

- Windows（当前开发与体验重点）
- Python `>= 3.13.5`
- Node.js 与 npm（构建或开发 WebUI 时需要）
- 一个支持原生 Tool Calling 的 OpenAI-compatible 模型服务

### 1. 安装 Python 依赖

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[test,attachments,knowledge]"
```

### 2. 构建 WebUI

```powershell
Set-Location webui
npm.cmd install
npm.cmd run build
Set-Location ..
```

### 3. 启动本地控制台

```powershell
.\.venv\Scripts\fleetops-console.exe webui --environment demo --port 8765
```

浏览器打开 `http://127.0.0.1:8765`，在 **Settings → Models** 中配置可用模型。`.env.example` 仅提供迁移与环境变量示例；真实 API Key 不应提交到仓库。

### 4. 开始一次受控任务

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

例如：

```text
检查当前项目的测试结构，找出最需要关注的三个风险点；不要修改文件。
```

或：

```text
修复当前工作区的配置加载错误，只修改相关文件；完成后运行对应测试，并总结实际变更与验证结果。
```

## CLI 常用操作

| 目标 | 命令 |
| --- | --- |
| 查看或恢复会话 | `/session` · `/sessions` · `/resume <session-id>` |
| 精确批准或拒绝当前动作 | `/approve` · `/approve-session` · `/deny` |
| 查看或限制操作边界 | `/workspace` · `/machines` · `/scope <hosts>` |
| 切换授权模式 | `/mode default` · `/mode full-auto` |
| 审查与管理数据 | `/details` · `/storage` · `/export <path>` · `/cleanup` |
| 控制当前任务 | `/queue` · `/cancel` · `/new` |

更多交互说明见 [CLI 使用指南](fleetops/console/README.md)。

## 授权模式

| 模式 | 适合谁 | 行为 |
| --- | --- | --- |
| `default` | 希望逐项审查的开发者和运维人员 | 有副作用动作先 prepare、冻结，再由用户精确批准。 |
| `full-auto` | 已冻结工作区与机器范围的受控自动化 | 范围内合格命令可自动执行；超出范围仍必须扩权。 |

`full-auto` 是应用层授权，而非操作系统沙箱。它会以启动 FleetOps 的当前用户权限执行命令。

## 项目结构

```text
fleetops/                 Python 产品内核、Agent Runtime、领域与基础设施
├── agents/               FleetOps Agent 与任务循环
├── application/          会话、知识、策略等应用服务
├── domain/               核心领域模型与约束
├── infrastructure/       SQLite、凭据、知识库、远程连接等适配器
├── tools/                受控工具与执行合同
├── console/              CLI 入口与交互
└── webui/                Python 包内的生产 WebUI 资源
webui/                    React / TypeScript 前端与端到端测试
config/                   Agent、插件与治理策略配置
infra/                    多节点演示与故障注入环境
tests/                    单元、集成、契约、端到端和评测测试
design_guidelines/       产品纲领、设计原则与阶段文档
```

## 验证与测试

从仓库根目录执行基础验证：

```powershell
.\scripts\test.ps1
```

也可以按层运行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit -q
.\.venv\Scripts\python.exe -m pytest tests/contract -q
.\.venv\Scripts\python.exe -m pytest tests/e2e -q
.\.venv\Scripts\lint-imports.exe
```

Docker SSH/SFTP 集成测试依赖本地演示环境：

```powershell
.\.venv\Scripts\python.exe -m pytest -m integration
```

## 安全边界与使用提醒

- 🔑 **绝不提交秘密。** `.env`、本地运行数据、审计和凭据目录已被忽略；提交前仍应检查 staged files。
- 🧱 **治理不是沙箱。** 受信 Tool、策略与范围约束不能替代容器、低权限账户或操作系统级隔离。
- ☁️ **云端模型意味着数据可能离开本机。** 请为模型供应商配置最小必要上下文和合规的数据处理策略。
- ⚠️ **当前 SSH 不验证服务端 host key。** 连接使用 `known_hosts=None`，无法抵抗中间人攻击；只应连接你能够接受该风险的网络与主机。
- 🧪 **先在测试环境验证。** 对生产服务器的写操作应保持精确审批、最小范围与可回滚方案。

## 接下来会更强的方向

- 更完整的模型供应商与模型配置体验
- 持续完善项目知识库、事故记忆与证据检索
- 让多主机 canary、失败停止和恢复验证覆盖更多真实场景
- 提升 WebUI 与桌面体验，同时保持本地优先和清晰边界

## 贡献与发布前说明

欢迎围绕可靠性、可验证性和安全治理改进这个项目。提交代码前请运行相关测试，并避免将个人目录、模型密钥、机器地址、会话数据库或本地运行证据加入版本控制。

在公开发布前，请为仓库补充明确的 `LICENSE`。在许可未确定前，其他人不能获得清晰的复制、修改与分发授权。

---

<div align="center">
  <strong>FleetOps Agent</strong><br />
  <sub>让 AI 参与真实工作，但把边界、证据与最终决定权留在你手里。</sub>
</div>
