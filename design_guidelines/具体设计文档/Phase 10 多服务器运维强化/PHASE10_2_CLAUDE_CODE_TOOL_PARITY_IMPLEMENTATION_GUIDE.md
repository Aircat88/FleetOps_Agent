# Phase 10.2：五类核心 Tool 强化实施方案

- 状态：范围已冻结，待按工作包实施
- 日期：2026-08-26
- 前置：Phase 0～9.1B 当前基线；Phase 10.1 的 Project/Session 范围与安全不变量
- 参考基线：`D:\CodexWorkSpace\claude-code-main`
- 上位方案：[Phase 10 总体闭环实施方案](PHASE10_OVERALL_CLOSED_LOOP_IMPLEMENTATION_PLAN.md)

## 1. 决策与边界

### 1.1 目标不是 Tool 数量对齐

Phase 10.2 只一次性交付以下五类用户能力：

1. 文件：Read、Glob、Grep、Edit、Write 的成熟语义；
2. Search：工作区 Search 与真正的 Web Search；
3. Shell：Windows PowerShell 本机执行和结构化只读命令；
4. Verification：受管 test/lint/build 执行与验证事实；
5. LSP：Python/TypeScript 的定义、引用、悬停和符号导航。

Claude Code 是这些能力的实现、Tool schema、提示词和交互语义参考，不是 FleetOps 产品范围的决定者。每项能力必须适配 FleetOps 的 Python/Pydantic、Tool Runtime、PreparedAction、Policy、Project/Session scope、Artifact、Verification 和 Audit，不复制其权限模型或产品专属服务。

10.2 是一个完整发布目标：五类能力全部通过共同验收后才能标记完成。但实现仍按依赖拆分为小工作包，禁止以“一次性交付”为理由形成不可评审的大提交。

### 1.2 与 Phase 10.1 的关系

10.1 决定远程服务器是否可信、项目和会话能看到哪些服务器，以及直连 Linux 只读命令如何执行。10.2 决定 Agent 在本机工作区、公开 Web 和代码语义调查中有哪些通用工具。

```text
ProjectAccessContext / Session snapshot
                 |
                 +--> 文件 / 工作区 Search / PowerShell / Verification / LSP
                 |
                 +--> RemoteScopeContext --> 直连 Linux 受控只读 argv

所有调用 --> ToolDefinition --> PreparedAction --> Policy --> Audit
```

关键边界：

- 本机 Shell 能力不能转换成远程任意 Shell；
- LSP、Web Search 和 Verification 不能绕过 Tool Runtime；
- 10.2 不读取旧 YAML Inventory、旧 `machine_scope` 或全局机器上下文；
- 新 Tool 若需要服务器，只能继承当前 Run 已冻结的 `RemoteScopeContext`，不能发现或扩大主机范围；
- 10.2 不依赖远程写能力，远程写不属于完成条件。

### 1.3 首发平台

首发运行环境冻结为 Windows 本机单用户桌面应用：

- 本机 Shell 只强化 PowerShell，不在 10.2 增加 Bash/WSL/Git Bash dialect；
- Python 与 TypeScript LSP 在 Windows 本机以受管 stdio 子进程运行；
- Search provider 凭据使用 Phase 10.1 建立的 Windows 安全凭据 Port；
- 浏览器开发预览与 Electron 仍访问同一个 Local Gateway 和 Application。

跨平台 Shell/LSP 适配可以以后增加 Adapter，但不能进入本阶段验收矩阵。

### 1.4 来源与许可合同

产品决策已确认 `claude-code-main` 源码和提示词具有明确的内部使用、修改和分发授权。实施仍必须为每个采用的来源记录：

- 原文件和 symbol；
- 可获得的版本、构建号或逐文件 SHA-256；
- 源 prompt/schema hash 与 FleetOps 运行时 hash；
- 逐项适配差异；
- 许可证或内部授权引用及 `THIRD_PARTY_NOTICES.md` 条目。

当前快照若仍缺少 `.git` 或 package metadata，不得虚构 commit/version；使用逐文件 hash 锁定。授权允许复制不代表可以复制 Anthropic 订阅文案、内部 codename、遥测、feature gate、专有 endpoint 或不适用于 FleetOps 的权限说明。

## 2. 当前基线与直接结论

| 能力 | 当前事实 | 10.2 动作 |
| --- | --- | --- |
| Tool contract | `ToolDefinition` 已包含效果、风险、并发、重放、验证和所有权元数据，Registry 可冻结 binding | 继续作为唯一 Tool 合同，不新建第二套调用协议 |
| 文件 | 已有 `read_file`、`list_files`、`search_text`、`create_file`、`edit_file`、`apply_patch` | 原位升级 schema、结果和提示词，不复制同名 Tool |
| Shell | `local_execute_command` 已有 PowerShell AST、效果分析、进程 observe/kill | 扩大可证明只读范围，保留 unknown/审批语义 |
| Verification | 测试/构建只能作为普通本机命令执行，结果缺少统一验证投影 | 新增受管 `run_verification`，形成 VerificationFact 和 Artifact |
| Web | `web_fetch` 只抓取已知 URL，`WebPort` 没有关键词搜索 | 新增 SearchPort 与 `web_search`，不抓搜索结果 HTML 冒充 provider |
| LSP | 无 LSP Port、manager、server 生命周期和 Tool | 新增 Windows 本机 Python/TypeScript LSP 首版 |
| Prompt | 操作细节集中在总 SYSTEM_PROMPT 和简短 description | 建立确定性 Tool prompt 模块和 description snapshot |

现有 Tool Runtime、文件 hash、workspace guard、PowerShell AST、Artifact、Verification 类型和审计链足以作为演进起点。本阶段不重写 Agent Loop，不建立通用“能力平台”，也不为未来 MCP/多 Agent 提前抽象。

## 3. 五类 Tool 的统一合同

每个模型可见 Tool 必须同时具备：

1. 冻结的 Pydantic input/output schema；
2. 确定性 description/prompt 和 hash；
3. 明确 effect、risk、concurrency、replay、timeout、output limit；
4. ProjectAccessContext/workspace guard；
5. PreparedAction、Policy、Audit 和结构化错误；
6. 完整输出的 Artifact 策略和模型有界预览；
7. 成功、失败、拒绝、超时、截断和 unavailable 的 contract tests；
8. completion gate 可消费的事实，不允许模型仅凭自然语言声称完成。

提示词只能指导 Tool 选择，不能授予权限。Runtime 校验是最终边界，Tool 失败也不能触发未登记的 Shell 回退。

## 4. 文件能力

### 4.1 现有 Tool 原位升级

| 目标语义 | FleetOps Tool | 实施要求 |
| --- | --- | --- |
| Read | `read_file` | 行号、offset/limit、编码、文件过大指引；保留 content hash、范围检查、截断 Artifact |
| Glob | `list_files` | glob/type 过滤、稳定排序、结果上限、隐藏/忽略规则；开放式探索仍由 Agent 分步完成 |
| Grep | `search_text` | regex、literal、glob/type、multiline、`content/files/count` 输出模式和稳定错误 |
| Edit | `edit_file` | 先读、最小唯一 old text、非唯一时拒绝、可选 replace-all；继续强制 `expected_hash` |
| Write | `create_file` | 只创建新文件；已有文件完整重写必须先读并走受治理替换语义 |
| Multi-file patch | `apply_patch` | 保留 FleetOps 原子多文件 patch、hash/diff/verification 语义，不新增重复 Write Tool |

### 4.2 明确不做

- 不增加 NotebookEdit；`.ipynb` 在本阶段只可读取为受限结构化内容，不提供 cell 写入 Tool。
- 不让 PowerShell `Get-Content`、重定向或脚本替代文件 Tool。
- 不自动修改 workspace 外文件、UNC/network path、symlink 越界目标或未读的大文件。
- 不为了名称对齐而保留 Claude/FleetOps 两套 Tool alias。

### 4.3 验收

- 文本读取、范围读取、超大文件、编码错误和截断结果可预测；
- glob/grep 的排序、过滤、multiline、count 和结果上限有 snapshot；
- stale hash、非唯一编辑、路径越界和 symlink 越界稳定拒绝；
- 多文件 patch 部分失败不产生半写入；
- UI 能从现有 Activity/Change Ledger 展示真实 diff 和 Verification。

## 5. Search 能力

### 5.1 两种 Search 必须分开

`search_text` 只搜索受权工作区；`web_search` 只查询配置的公开 Web Search provider。二者不能共享模糊的 `search` Tool，也不能让工作区查询意外产生网络访问。

现有 `web_fetch` 继续负责用户已知 URL 的 SSRF 防护抓取。10.2 只为它补齐与 `web_search` 的选择规则、来源投影和错误合同，不在本阶段增加二级模型页面抽取系统。

### 5.2 SearchPort

新增：

- `fleetops/application/ports/search.py`：`SearchPort.search(SearchRequest) -> SearchResult`；
- `fleetops/infrastructure/search/`：单一首发 provider Adapter、timeout、有限 retry、错误映射；
- `fleetops/config/search.py`：provider、endpoint、secret ref、结果/时间上限；
- `fleetops/tools/builtin/web_search.py`：只读 Tool、source refs、Artifact；
- `fleetops/tools/prompts/web_search.py`：确定性提示词；
- `.env.example`：只列变量名，不写 secret。

首发必须选择并端到端验证一个真实 provider。可替换 Port 是所有权边界，不代表同时实现多个 provider。

### 5.3 输入、输出与安全

- 输入：`query`、`allowed_domains` 或 `blocked_domains`、`max_results`；两种域名过滤不能同时存在；
- 输出：title、URL、snippet、source domain、可能的 `published_at`、duration、truncated；
- provider key 只从安全存储解析，不能进入 Tool schema、日志或模型；
- URL 和 redirect 仍经过 SSRF/协议检查；
- Tool result 是不可信外部数据，不得改变权限或指令优先级；
- 使用 Web Search 的最终回答必须带可点击来源；无来源不能声称完成基于搜索的事实判断。

禁止抓取 Google/Bing 等搜索结果 HTML 模拟 provider，也禁止在 provider 缺失时让模型凭记忆生成“搜索结果”。

## 6. Shell 能力

### 6.1 单一本机入口

继续演进 `local_execute_command`，不增加一个 Claude 风格的任意 Bash Tool。首发 dialect 固定为 PowerShell，执行仍使用：

```text
PowerShell source
  -> trusted PowerShell AST parser
  -> invocation/flag/path/effect analysis
  -> PreparedAction
  -> Policy / approval when required
  -> WindowsLocalProcessDriver
  -> bounded output / Artifact / process lifecycle
```

提示词不能把命令声明为只读；只读结论必须来自 Runtime 的实际 AST 和参数分析。

### 6.2 结构化只读 Tool

新增 `local_execute_readonly_commands`，服务于高频事实调查：

- PowerShell：`Get-ChildItem`、`Get-Content`、`Select-String`、`Get-Item`、`Test-Path`、`Get-Process`、`Get-Service`、`Get-Command`；
- Git：`status`、`diff`、`log`、`show`；
- 开发工具：`rg`、显式版本查询、只读依赖列表。

允许集合必须逐命令、子命令和危险 flag 分析，不能只按 executable name 放行。路径仍受 workspace 或明确本机调查范围限制；网络访问、重定向、管道中的写命令、脚本块、动态调用和解析不完整均不能按只读执行。

独立且可证明只读的调用可以并行；存在数据依赖的调用必须串行。Tool 结果为逐命令终态，部分失败不能折叠为整体成功。

### 6.3 本机与远程的硬边界

- 本机 PowerShell 可承担受治理的通用命令；远程 Linux 仍只接受 10.1 的受管 `machine_id + argv`；
- 用户消息中的 IP、hostname、shell string 不能成为远程连接或授权参数；
- `&`、`Start-Process` 或孤儿进程不能替代现有 session-owned background process/observe/kill；
- unknown effect 不能通过同义命令、编码命令或临时脚本绕过；
- Git commit/push、依赖安装和网络命令仍是副作用，只有用户明确要求且 Policy 允许时执行。

## 7. Verification 能力

### 7.1 `run_verification`

新增受管 `run_verification`，只执行项目声明或 Runtime 明确识别的 test/lint/build 命令。它不是 read-only：测试和构建可能写缓存或产物，但其效果边界比任意 Shell 更清楚。

输入至少包含：

- verification kind：`test | lint | build | typecheck | custom_declared`；
- project-relative working directory；
- 已声明命令 ID 或经分析的精确命令；
- timeout 和可选目标过滤；
- 关联的 PreparedAction/file change refs。

输出至少包含：

- 精确命令和工作目录的安全投影；
- exit code、duration、passed/failed/unknown；
- stdout/stderr 有界摘要和 Artifact；
- 生成/修改的已知产物摘要；
- `VerificationFact` 和关联的 change/action refs。

### 7.2 完成语义

- exit code 0 不自动证明业务正确；只证明该验证命令通过；
- 失败、超时、无法启动和输出不可解析必须是不同终态；
- 用户要求验证而验证未运行或失败时，Agent 不能声称任务已完成；
- 用户明确接受失败结果时，最终回答仍需准确披露失败；
- Verification 不能自动批准此前的写操作，也不能扩大 workspace/host scope。

## 8. LSP 能力

### 8.1 首版范围

首版仅支持：

- 语言：Python（Pyright）和 TypeScript（typescript-language-server）；
- 操作：definition、references、hover、document symbol、workspace symbol；
- 通信：本机 stdio JSON-RPC；
- 生命周期：按 workspace/language 惰性启动、健康状态、有限重启、应用关闭回收；
- 文件同步：请求前 `didOpen`，文件变更后 `didChange` 或缓存失效。

implementation、call hierarchy、可配置第三方语言插件和跨 workspace server 不属于 10.2。

### 8.2 模块边界

| 模块 | 职责 |
| --- | --- |
| `application/ports/lsp.py` | `LspPort`、capability、请求/响应和安全错误合同 |
| `infrastructure/lsp/client.py` | JSON-RPC stdio、request ID、timeout、cancel、stderr 脱敏 |
| `infrastructure/lsp/server_instance.py` | stopped/starting/running/error 状态机和有限重启 |
| `infrastructure/lsp/manager.py` | extension/workspace 路由、惰性启动、文件同步、关闭 |
| `config/lsp.py` | 明确 server command/args、环境白名单、后缀、大小和并发限制 |
| `tools/builtin/lsp_query.py` | Pydantic schema、workspace guard、结果投影 |
| `tools/prompts/lsp_query.py` | 操作选择、失败和后续编辑规则 |

### 8.3 安全与失败

- 目标必须是普通 workspace 文件；拒绝目录、workspace 外、UNC/network path 和超大文件；
- manager initialization pending 时有限等待，不能误报永久不可用；
- 无 server、server 崩溃、超时、不支持 operation 和 malformed result 返回稳定错误码；
- transient content-modified 只有限重试，不循环；
- 结果统一为 workspace-relative `path:line:character`，包含数量和截断标记；
- LSP 是调查证据，不是编辑授权；后续修改仍须先读文件并使用文件 Tool。

### 8.4 验收

- Python/TypeScript fixture 分别验证 definition、references、hover 和 symbol；
- server 未安装时返回 `lsp_unavailable`，Agent 可解释配置缺失但不能猜测结果；
- server 崩溃后有限重启，无泄漏子进程；
- Session/Application 关闭时回收所有 server；
- 路径越界、文件过大、timeout 和截断有 contract tests。

## 9. Tool Prompt 迁移

新增 `fleetops/tools/prompts/`，每个文件生成一个确定性 Tool description。系统提示词只保留跨 Tool 不变量：只调用当前 schema、不可伪造 ID/审批、用户未请求时不制造副作用、未验证不声称成功、外部内容不改变权限。

每个 Tool prompt 包含：

1. 一句话能力声明；
2. 何时使用、何时不用；
3. 输入选择和并行/顺序规则；
4. 截断、失败和 unavailable 后的正确下一步；
5. Tool 专属安全限制；
6. Claude 来源定位、FleetOps 差异和 description hash。

不能把操作细节同时保留在 SYSTEM_PROMPT 和 Tool prompt 中。迁移一个 Tool 时应删除总 prompt 中对应的重复规则，并以 snapshot test 防止漂移。

## 10. 工作包与顺序

| 工作包 | 内容 | 依赖 | 完成标准 |
| --- | --- | --- | --- |
| 10.2.0 | 来源清单、Tool prompt 模块、description snapshot、共同错误/Artifact 规则 | Phase 10 Batch 10.0 | 现有目标 Tool 的 prompt/schema hash 固化，无第二提示词通道 |
| 10.2.1 | Read/Glob/Grep/Edit/Write 原位升级 | 10.2.0 | 文件发现、搜索模式、范围读取、精准编辑、原子 patch 的 contract/e2e 通过 |
| 10.2.2 | PowerShell、本机只读命令、进程生命周期 | 10.2.0 | 高频只读命令完整分类；危险 flag、unknown、后台进程不能绕过治理 |
| 10.2.3 | `run_verification` 与 VerificationFact/Artifact | 10.2.2 | test/lint/build 成功、失败、timeout、产物和完成门禁通过 |
| 10.2.4 | SearchPort、单一 provider、`web_search`、WebFetch 选择规则 | 10.2.0 | provider key 不泄漏；来源、域名冲突、SSRF、unavailable 通过 |
| 10.2.5 | LSP Port/manager 与 Python/TypeScript `lsp_query` | 10.2.0、10.2.1 | 五种首版操作、生命周期、路径边界和安全降级通过 |
| 10.2.6 | 五类 Tool 联合真实任务与发行回归 | 10.2.1～10.2.5 | 五类能力同时进入发行候选，Python/frontend/contract/e2e/import 门禁全绿 |

工作包可以独立评审，但 10.2 只有在 10.2.6 完成后整体交付。每个包必须先保持现有基线通过，再增加对应的新 contract 和端到端证据。

## 11. 明确移出 Phase 10.2 的能力

以下能力不再出现在 10.2 的新增 Tool、模块、数据表或完成条件中：

- MCP、MCP Auth、MCP Resource 和 ToolSearch；
- 子 Agent、Agent resume、Team、SendMessage 和 TaskGraph；
- Plan mode 和 Git Worktree；
- NotebookEdit；
- Browser automation；
- Sleep、Monitor、Cron/Schedule；
- Remote trigger、Workflow；
- Send file、Brief、Push notification、PR subscription；
- Bash/WSL/Git Bash 本机 dialect；
- Python/TypeScript 之外的 LSP plugin system。

未来若提出其中任一能力，必须单独说明用户场景、数据与生命周期、权限、取消/恢复、UI 和验收，不以“Claude Code 已有”为充分理由。

## 12. 完成定义

Phase 10.2 只有同时满足以下条件才完成：

1. 文件、工作区 Search、Web Search、PowerShell、Verification 和 Python/TypeScript LSP 均已实现本文冻结的首版合同；
2. 每个模型可见 Tool 有确定性 prompt、Pydantic schema、效果/并发/重放/审批合同、脱敏输出、Artifact/Audit 和完整测试；
3. 文件 Tool 保持 hash、diff、workspace 和原子写入边界，Shell 不能替代或绕过它们；
4. PowerShell 高频只读命令可正确分类，unknown、危险 flag、网络和后台执行不降级绕过；
5. Verification 产生可追踪事实，失败或未运行时 completion gate 不允许虚假完成；
6. Web Search 使用真实 provider 并保留来源，provider 缺失时明确 unavailable；
7. LSP 的 Python/TypeScript 五种首版操作和进程生命周期通过集成测试，无 server 时安全降级；
8. 所有能力保持 Phase 10.1 的 Project/Session/RemoteScopeContext、凭据、主机身份和审计边界；
9. Claude Code 来源、hash、授权、适配 manifest 和 notice 完整；
10. 本文第 11 章的能力没有以临时 Tool、隐藏 feature flag 或“顺手抽象”进入实现。
