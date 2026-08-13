# ADR-0001：保留确定性 Calculator

- 状态：接受
- 默认可见性：开启，后续按真实调用质量复评
- Capability boundary：无外部副作用、受限语法的确定性纯计算
- Protocol：internal
- Authority owner：calculator evaluator
- Effect owner / mode：Tool handler / static none

## 决策

Phase 6.2 不删除 `calculator_calculate_expression`。它不是语言或业务场景枚举，而是受限、可复现且无副作用的计算协议。现有 E2E 已覆盖模型选择 Tool、结构化结果回传、最终回答和无外部访问；单元测试覆盖非法语法与 Schema。

## 替代方案与证据

模型直接心算适合极简单表达式，但不能提供同等的确定性和可复现性。通用本机执行能够计算，却扩大权限、Shell 和运行时表面。不能仅因参考项目没有 Calculator 就删除本能力。

保留的证据入口：`tests/unit/tools/test_calculator_calculate_expression.py`、`tests/unit/tools/test_tool_runtime.py`、`tests/e2e/test_tool_plugin_loop.py`。

## 反事实与任务样例

算术、单位无关的聚合和公式复核都复用同一表达式协议；把问题中的 Python、Java、服务名或客户名替换后无需修改 Tool、Port 或 Adapter。

## 复评触发条件

真实模型回归若显示误调用率、上下文成本或失败率持续高于通用执行替代路径，则从默认集移除；若表达式协议需要文件、网络或任意代码执行，则拒绝扩张并改走受治理通用执行。
