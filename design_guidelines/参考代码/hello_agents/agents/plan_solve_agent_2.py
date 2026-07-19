"""Plan and Solve Agent 2.0 - 支持多轮澄清的规划执行智能体"""

import json
from dataclasses import dataclass
from typing import Optional, List, Dict, TYPE_CHECKING, Any, AsyncGenerator, Callable, Union, Tuple

from ..core.agent import Agent
from ..core.llm import HelloAgentsLLM
from ..core.config import Config
from ..core.message import Message
from ..core.streaming import StreamEvent, StreamEventType
from ..core.lifecycle import LifecycleHook

if TYPE_CHECKING:
    from ..tools.registry import ToolRegistry


ClarificationProvider = Callable[[List[str], int, List[Dict[str, Any]]], Union[str, List[str], Dict[str, str]]]


@dataclass
class PlanningDecision:
    """规划阶段单轮判断结果"""

    status: str
    analysis: str
    questions: List[str]
    steps: List[str]

    @property
    def is_ready(self) -> bool:
        """是否已经具备生成计划所需的信息"""
        return self.status == "ready" and bool(self.steps)

    @property
    def need_clarification(self) -> bool:
        """是否还需要用户补充关键信息"""
        return self.status == "need_clarification" and bool(self.questions)


class InteractivePlanner:
    """交互式规划器 - 先判断信息是否完整，不完整则多轮反问用户"""

    def __init__(
        self,
        llm_client: HelloAgentsLLM,
        system_prompt: Optional[str] = None,
        max_clarification_rounds: int = 3,
        clarification_provider: Optional[ClarificationProvider] = None,
        allow_assumption_on_max_rounds: bool = True
    ):
        self.llm_client = llm_client
        self.system_prompt = system_prompt or """你是一个顶级的AI规划专家。你的任务不是立刻规划，而是先判断用户需求是否足够明确。

## 工作流程
1. 首先理解用户的原始诉求，判断是否具备生成可执行计划的关键信息。
2. 如果信息完整，直接生成按逻辑顺序排列的行动计划。
3. 如果信息不足，只围绕关键缺口反问用户，不要询问无关细节。
4. 每轮收到用户补充后，结合原始需求、上一轮分析、上一轮问题和用户回答继续判断。
5. 生成最终 steps 时，必须综合所有澄清问答，将用户确认的约束、选择和细节写入对应步骤。

## 反问原则
- 问题必须具体、可回答、能减少计划歧义。
- 不要一次提出过多问题，优先问最影响计划质量的问题。
- 如果存在多个可选方向且用户没有表态，必须反问确认。"""
        self.max_clarification_rounds = max_clarification_rounds
        self.clarification_provider = clarification_provider
        self.allow_assumption_on_max_rounds = allow_assumption_on_max_rounds

    def plan(self, question: str, **kwargs) -> List[str]:
        """
        通过“分析 -> 反问 -> 再分析”的循环生成计划

        Args:
            question: 用户原始需求
            **kwargs: LLM调用参数，也可传入 clarification_provider、clarification_answers 等控制参数

        Returns:
            步骤列表
        """
        print("--- 正在生成计划 ---")

        max_rounds = kwargs.pop("max_clarification_rounds", self.max_clarification_rounds)
        provider = kwargs.pop("clarification_provider", self.clarification_provider)
        clarification_answers = list(kwargs.pop("clarification_answers", []))
        allow_assumption = kwargs.pop("allow_assumption_on_max_rounds", self.allow_assumption_on_max_rounds)

        planning_history: List[Dict[str, Any]] = []

        round_index = 1

        while round_index <= max_rounds + 1:
            print(f"\n--- 规划分析第 {round_index} 轮 ---")

            force_plan = round_index > max_rounds and allow_assumption
            decision = self._analyze_and_decide(
                question=question,
                planning_history=planning_history,
                force_plan=force_plan,
                **kwargs
            )

            self._print_analysis(decision)

            if decision.is_ready:
                self._print_plan(decision.steps)
                return decision.steps

            if not decision.need_clarification:
                print("❌ 模型未能给出有效计划或澄清问题")
                return []

            if round_index > max_rounds:
                print("❌ 已达到最大澄清轮次，仍无法生成有效计划")
                return []

            answer = self._ask_clarification(
                questions=decision.questions,
                round_index=round_index,
                planning_history=planning_history,
                provider=provider,
                clarification_answers=clarification_answers
            )

            # 记录本轮分析、问题与用户回答，下一轮会完整注入上下文。
            planning_history.append({
                "round": round_index,
                "analysis": decision.analysis,
                "questions": decision.questions,
                "answer": answer
            })

            round_index += 1

        return []

    def _analyze_and_decide(
        self,
        question: str,
        planning_history: List[Dict[str, Any]],
        force_plan: bool = False,
        **kwargs
    ) -> PlanningDecision:
        """调用 LLM 判断当前信息是否足够，足够则生成计划，不足则生成澄清问题"""
        plan_tool = self._build_planning_tool()

        user_prompt = self._build_planning_prompt(
            question=question,
            planning_history=planning_history,
            force_plan=force_plan
        )

        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_prompt}
        ]

        try:
            response = self.llm_client.invoke_with_tools(
                messages=messages,
                tools=[plan_tool],
                # DeepSeek thinking 模式不支持强制指定某个工具，使用 auto 兼容更多模型。
                tool_choice="auto",
                **kwargs
            )

            if not response.tool_calls:
                decision = self._parse_decision_from_content(response.content)
                if decision:
                    return decision

                return PlanningDecision(
                    status="need_clarification",
                    analysis="模型未返回结构化工具调用，也未返回可解析的 JSON。",
                    questions=["请补充你希望完成的具体目标、约束条件和成功标准。"],
                    steps=[]
                )

            tool_call = response.tool_calls[0]
            try:
                arguments = json.loads(tool_call.arguments)
            except json.JSONDecodeError:
                decision = self._parse_decision_from_content(tool_call.arguments)
                if decision:
                    return decision

                print("⚠️ 工具参数不是合法 JSON，改用普通 JSON 响应重试规划。")
                decision = self._invoke_plain_json_decision(messages, **kwargs)
                if decision:
                    return decision
                raise

            return self._normalize_decision(arguments)

        except Exception as e:
            print(f"❌ 规划分析时发生错误: {e}")
            decision = self._invoke_plain_json_decision(messages, **kwargs)
            if decision:
                return decision

            return PlanningDecision(
                status="need_clarification",
                analysis=f"规划分析异常：{e}",
                questions=[],
                steps=[]
            )

    def _invoke_plain_json_decision(
        self,
        messages: List[Dict[str, str]],
        **kwargs
    ) -> Optional[PlanningDecision]:
        """工具调用不可用或参数不合法时，退回普通 JSON 文本响应。"""
        try:
            response = self.llm_client.invoke(messages, **kwargs)
        except Exception as e:
            print(f"❌ JSON 规划重试失败: {e}")
            return None

        return self._parse_decision_from_content(response.content)

    def _parse_decision_from_content(self, content: Optional[str]) -> Optional[PlanningDecision]:
        """当模型未触发工具调用时，从 JSON 文本中兜底解析规划结果。"""
        if not content:
            return None

        text = content.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            text = "\n".join(lines).strip()

        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end >= start:
            text = text[start:end + 1]

        try:
            return self._normalize_decision(json.loads(text))
        except json.JSONDecodeError:
            return None

    def _build_planning_tool(self) -> Dict[str, Any]:
        """构建规划阶段的结构化输出工具"""
        return {
            "type": "function",
            "function": {
                "name": "decide_plan_or_ask",
                "description": "判断信息是否足够；足够则生成计划，不足则提出澄清问题",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["ready", "need_clarification"],
                            "description": "ready 表示可以规划；need_clarification 表示需要继续反问"
                        },
                        "analysis": {
                            "type": "string",
                            "description": "当前对用户需求完整性的分析，说明为什么可以规划或为什么需要反问"
                        },
                        "questions": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "当 status=need_clarification 时填写，按重要性排序的澄清问题；当 status=ready 时必须返回空数组"
                        },
                        "steps": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "当 status=ready 时填写，按顺序排列的执行步骤列表，且必须融合澄清问答中确认的约束、选择和细节；当 status=need_clarification 时必须返回空数组"
                        }
                    },
                    "required": ["status", "analysis", "questions", "steps"]
                }
            }
        }

    def _normalize_decision(self, arguments: Dict[str, Any]) -> PlanningDecision:
        """规范化模型返回结果，保证 status 与 questions/steps 的业务语义一致"""
        status = arguments.get("status", "need_clarification")
        analysis = arguments.get("analysis", "")
        questions = arguments.get("questions", []) or []
        steps = arguments.get("steps", []) or []

        # strict mode 友好：questions 和 steps 都保留必填，但未使用的一侧必须为空数组。
        if status == "ready":
            questions = []
        elif status == "need_clarification":
            steps = []
        else:
            status = "need_clarification"
            steps = []

        return PlanningDecision(
            status=status,
            analysis=analysis,
            questions=questions,
            steps=steps
        )

    def _build_planning_prompt(
        self,
        question: str,
        planning_history: List[Dict[str, Any]],
        force_plan: bool = False
    ) -> str:
        """构建包含原始需求与历轮澄清记录的规划提示"""
        history_text = self._format_planning_history(planning_history)
        force_instruction = ""
        if force_plan:
            force_instruction = """

注意：已经达到最大澄清轮次。请基于现有信息做最合理假设并生成计划，不要继续反问。
计划步骤中可以显式写明需要采用的假设。"""

        return f"""# 原始用户需求
{question}

# 已有澄清历史
{history_text if history_text else "无"}

# 你的任务
请判断当前信息是否足够生成可执行计划。
- 如果足够：status 返回 ready，questions 必须返回空数组，steps 返回行动计划。
- 如果不足：status 返回 need_clarification，steps 必须返回空数组，questions 返回必须向用户确认的问题。
- 生成 steps 时必须综合所有澄清问答，将用户确认的约束、选择和细节写入对应步骤。
- 反问问题请只覆盖关键缺口，不要泛泛询问。
- 优先调用 decide_plan_or_ask 工具返回结果；如果当前模型或接口没有触发工具调用，请只返回同结构 JSON，不要输出额外解释。{force_instruction}"""

    def _format_planning_history(self, planning_history: List[Dict[str, Any]]) -> str:
        """格式化多轮澄清历史，让模型能看到上一轮分析、问题与用户回答"""
        if not planning_history:
            return ""

        lines = []
        for item in planning_history:
            lines.append(f"第 {item['round']} 轮分析：{item.get('analysis', '')}")
            lines.append("提出的问题：")
            for index, question in enumerate(item.get("questions", []), 1):
                lines.append(f"问题{index}：{question}")
            lines.append(f"用户回答：{item.get('answer', '')}")
            lines.append("")

        return "\n".join(lines).strip()

    def _ask_clarification(
        self,
        questions: List[str],
        round_index: int,
        planning_history: List[Dict[str, Any]],
        provider: Optional[ClarificationProvider],
        clarification_answers: List[Any]
    ) -> str:
        """按规定格式展示澄清问题，并获取用户回答"""
        print("\n信息还不完整，需要先确认以下问题：")
        for index, question in enumerate(questions, 1):
            print(f"问题{index}：{question}")

        answer = self._get_clarification_answer(
            questions=questions,
            round_index=round_index,
            planning_history=planning_history,
            provider=provider,
            clarification_answers=clarification_answers
        )

        print(f"\n用户补充：{answer}")
        return answer

    def _get_clarification_answer(
        self,
        questions: List[str],
        round_index: int,
        planning_history: List[Dict[str, Any]],
        provider: Optional[ClarificationProvider],
        clarification_answers: List[Any]
    ) -> str:
        """获取澄清回答，优先使用回调，其次使用预置答案，最后走 CLI 输入"""
        if provider:
            return self._normalize_answer(provider(questions, round_index, planning_history), questions)

        if clarification_answers:
            return self._normalize_answer(clarification_answers.pop(0), questions)

        try:
            return input("请回答以上问题：").strip()
        except EOFError:
            return ""

    def _normalize_answer(self, raw_answer: Any, questions: List[str]) -> str:
        """将不同形式的回答统一为文本，方便写入规划历史"""
        if raw_answer is None:
            return ""

        if isinstance(raw_answer, str):
            return raw_answer.strip()

        if isinstance(raw_answer, list):
            return "\n".join([
                f"问题{index}回答：{answer}"
                for index, answer in enumerate(raw_answer, 1)
            ])

        if isinstance(raw_answer, dict):
            lines = []
            for index, question in enumerate(questions, 1):
                answer = raw_answer.get(question, raw_answer.get(str(index), raw_answer.get(f"问题{index}", "")))
                lines.append(f"问题{index}回答：{answer}")
            return "\n".join(lines)

        return str(raw_answer)

    def _print_analysis(self, decision: PlanningDecision):
        """打印当前轮规划分析"""
        if decision.analysis:
            print(f"规划分析：{decision.analysis}")

    def _print_plan(self, plan: List[str]):
        """打印生成的计划"""
        print("✅ 计划已生成:")
        for index, step in enumerate(plan, 1):
            print(f"  {index}. {step}")


class Executor:
    """执行器 - 负责按计划逐步执行（支持 Function Calling）"""

    def __init__(
        self,
        llm_client: HelloAgentsLLM,
        system_prompt: Optional[str] = None,
        tool_registry: Optional['ToolRegistry'] = None,
        enable_tool_calling: bool = True,
        max_tool_iterations: int = 3
    ):
        self.llm_client = llm_client
        self.system_prompt = system_prompt or """你是一位顶级的AI执行专家。你的任务是严格按照给定的计划，一步步地解决问题。
请专注于解决当前步骤，并输出该步骤的最终答案。"""
        self.tool_registry = tool_registry
        self.enable_tool_calling = enable_tool_calling and tool_registry is not None
        self.max_tool_iterations = max_tool_iterations

    def execute(self, question: str, plan: List[str], **kwargs) -> str:
        """
        按计划执行任务（支持 Function Calling）

        Args:
            question: 原始问题
            plan: 执行计划
            **kwargs: LLM调用参数

        Returns:
            最终答案
        """
        history = []
        final_answer = ""

        print("\n--- 正在执行计划 ---")
        for i, step in enumerate(plan, 1):
            print(f"\n-> 正在执行步骤 {i}/{len(plan)}: {step}")

            context = f"""# 原始问题:
{question}

# 完整计划:
{self._format_plan(plan)}

# 历史步骤与结果:
{self._format_history(history) if history else "无"}

# 当前步骤:
{step}

请执行当前步骤并给出结果。"""

            response_text = self._execute_step(context, **kwargs)

            history.append({"step": step, "result": response_text})
            final_answer = response_text
            print(f"✅ 步骤 {i} 已完成，结果: {final_answer}")

        return final_answer

    def _format_plan(self, plan: List[str]) -> str:
        """格式化计划列表"""
        return "\n".join([f"{i}. {step}" for i, step in enumerate(plan, 1)])

    def _format_history(self, history: List[Dict[str, str]]) -> str:
        """格式化历史记录"""
        return "\n\n".join([f"步骤 {i}: {h['step']}\n结果: {h['result']}"
                           for i, h in enumerate(history, 1)])

    def _execute_step(self, context: str, **kwargs) -> str:
        """
        执行单个步骤（支持 Function Calling）

        Args:
            context: 上下文信息
            **kwargs: 其他参数

        Returns:
            步骤执行结果
        """
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": context}
        ]

        if not self.enable_tool_calling or not self.tool_registry:
            llm_response = self.llm_client.invoke(messages, **kwargs)
            return llm_response.content if hasattr(llm_response, 'content') else str(llm_response)

        from .simple_agent import SimpleAgent

        temp_agent = SimpleAgent(
            name="temp_executor",
            llm=self.llm_client,
            tool_registry=self.tool_registry
        )
        tool_schemas = temp_agent._build_tool_schemas()

        current_iteration = 0

        while current_iteration < self.max_tool_iterations:
            current_iteration += 1

            try:
                response = self.llm_client.invoke_with_tools(
                    messages=messages,
                    tools=tool_schemas,
                    tool_choice="auto",
                    **kwargs
                )
            except Exception as e:
                print(f"❌ LLM 调用失败: {e}")
                break

            tool_calls = response.tool_calls
            if not tool_calls:
                return response.content or ""

            messages.append({
                "role": "assistant",
                "content": response.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": tc.arguments
                        }
                    }
                    for tc in tool_calls
                ]
            })

            for tool_call in tool_calls:
                tool_name = tool_call.name
                tool_call_id = tool_call.id

                try:
                    arguments = json.loads(tool_call.arguments)
                except json.JSONDecodeError as e:
                    print(f"❌ 工具参数解析失败: {e}")
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "content": f"错误：参数格式不正确 - {str(e)}"
                    })
                    continue

                result = temp_agent._execute_tool_call(tool_name, arguments)

                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call_id,
                    "content": result
                })

        if current_iteration >= self.max_tool_iterations:
            llm_response = self.llm_client.invoke(messages, **kwargs)
            return llm_response.content if hasattr(llm_response, 'content') else str(llm_response)

        return ""


class PlanSolveAgent20(Agent):
    """
    Plan and Solve Agent 2.0 - 多轮澄清后再规划执行的智能体

    这个Agent能够：
    1. 首次读取用户需求并判断信息是否完整
    2. 信息不足时按“问题1、问题2...”格式反问用户
    3. 将原始需求、上一轮分析、问题和用户回答组成规划历史
    4. 在 while-like 循环内反复判断，直到生成计划或达到最大澄清轮次
    5. 保持先 plan 再 execute 的主体流程
    """

    def __init__(
        self,
        name: str,
        llm: HelloAgentsLLM,
        system_prompt: Optional[str] = None,
        config: Optional[Config] = None,
        planner_prompt: Optional[str] = None,
        executor_prompt: Optional[str] = None,
        tool_registry: Optional['ToolRegistry'] = None,
        enable_tool_calling: bool = True,
        max_tool_iterations: int = 3,
        max_clarification_rounds: int = 3,
        clarification_provider: Optional[ClarificationProvider] = None,
        allow_assumption_on_max_rounds: bool = True
    ):
        """
        初始化 PlanSolveAgent20

        Args:
            name: Agent名称
            llm: LLM实例
            system_prompt: 系统提示词（Agent级别）
            config: 配置对象
            planner_prompt: 规划器的系统提示词（可选）
            executor_prompt: 执行器的系统提示词（可选）
            tool_registry: 工具注册表（可选）
            enable_tool_calling: 是否启用工具调用
            max_tool_iterations: 最大工具调用迭代次数
            max_clarification_rounds: 最大澄清轮次
            clarification_provider: 澄清回答提供器，便于接入UI或自动化测试
            allow_assumption_on_max_rounds: 达到最大澄清轮次后是否允许模型基于假设强制规划
        """
        super().__init__(
            name,
            llm,
            system_prompt,
            config,
            tool_registry=tool_registry
        )

        self.planner = InteractivePlanner(
            self.llm,
            planner_prompt,
            max_clarification_rounds=max_clarification_rounds,
            clarification_provider=clarification_provider,
            allow_assumption_on_max_rounds=allow_assumption_on_max_rounds
        )
        self.executor = Executor(
            self.llm,
            executor_prompt,
            tool_registry=tool_registry,
            enable_tool_calling=enable_tool_calling,
            max_tool_iterations=max_tool_iterations
        )

    def run(self, input_text: str, **kwargs) -> str:
        """
        运行 Plan and Solve Agent 2.0

        Args:
            input_text: 要解决的问题
            **kwargs: 其他参数

        Returns:
            最终答案
        """
        print(f"\n🤖 {self.name} 开始处理问题: {input_text}")

        planner_kwargs, execution_kwargs = self._split_runtime_kwargs(kwargs)

        plan = self.planner.plan(input_text, **planner_kwargs)
        if not plan:
            final_answer = "无法生成有效的行动计划，任务终止。"
            print(f"\n--- 任务终止 ---\n{final_answer}")

            self.add_message(Message(input_text, "user"))
            self.add_message(Message(final_answer, "assistant"))

            return final_answer

        final_answer = self.executor.execute(input_text, plan, **execution_kwargs)
        print(f"\n--- 任务完成 ---\n最终答案: {final_answer}")

        self.add_message(Message(input_text, "user"))
        self.add_message(Message(final_answer, "assistant"))

        return final_answer

    def _split_runtime_kwargs(self, kwargs: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        """拆分规划阶段控制参数，避免传递给执行阶段的 LLM 调用"""
        planner_only_keys = {
            "max_clarification_rounds",
            "clarification_provider",
            "clarification_answers",
            "allow_assumption_on_max_rounds"
        }

        planner_kwargs = dict(kwargs)
        execution_kwargs = {
            key: value for key, value in kwargs.items()
            if key not in planner_only_keys
        }

        return planner_kwargs, execution_kwargs

    async def arun_stream(
        self,
        input_text: str,
        on_start: LifecycleHook = None,
        on_finish: LifecycleHook = None,
        on_error: LifecycleHook = None,
        **kwargs
    ) -> AsyncGenerator[StreamEvent, None]:
        """
        PlanSolveAgent20 的流式执行

        注意：规划阶段仍使用同步的多轮澄清逻辑；执行阶段沿用原 PlanSolveAgent 的流式输出方式。
        如果需要在 Web/UI 中使用澄清流程，建议通过 clarification_provider 接管用户回答。
        """
        yield StreamEvent.create(
            StreamEventType.AGENT_START,
            self.name,
            input_text=input_text
        )

        try:
            yield StreamEvent.create(
                StreamEventType.STEP_START,
                self.name,
                phase="planning",
                description="多轮澄清并生成执行计划"
            )

            print(f"\n🤖 {self.name} 开始处理问题: {input_text}")

            planner_kwargs, execution_kwargs = self._split_runtime_kwargs(kwargs)
            plan = self.planner.plan(input_text, **planner_kwargs)

            if not plan:
                error_msg = "无法生成有效的行动计划，任务终止。"

                yield StreamEvent.create(
                    StreamEventType.ERROR,
                    self.name,
                    error=error_msg,
                    phase="planning"
                )

                yield StreamEvent.create(
                    StreamEventType.AGENT_FINISH,
                    self.name,
                    result=error_msg
                )

                self.add_message(Message(input_text, "user"))
                self.add_message(Message(error_msg, "assistant"))
                return

            yield StreamEvent.create(
                StreamEventType.STEP_FINISH,
                self.name,
                phase="planning",
                plan=plan,
                total_steps=len(plan)
            )

            step_results = []

            for i, step_description in enumerate(plan):
                step_num = i + 1

                yield StreamEvent.create(
                    StreamEventType.STEP_START,
                    self.name,
                    phase="execution",
                    step=step_num,
                    total_steps=len(plan),
                    description=step_description
                )

                print(f"\n--- 步骤 {step_num}/{len(plan)} ---")
                print(f"📋 {step_description}")

                context = "\n".join([
                    f"步骤 {j+1}: {plan[j]} -> {step_results[j]}"
                    for j in range(len(step_results))
                ])

                prompt = f"""原始问题: {input_text}

完整计划:
{chr(10).join([f"{j+1}. {s}" for j, s in enumerate(plan)])}

已完成的步骤:
{context if context else "无"}

当前步骤: {step_description}

请执行当前步骤并给出结果。"""

                messages = [{"role": "user", "content": prompt}]

                step_result = ""
                async for chunk in self.llm.astream_invoke(messages, **execution_kwargs):
                    step_result += chunk

                    yield StreamEvent.create(
                        StreamEventType.LLM_CHUNK,
                        self.name,
                        chunk=chunk,
                        phase="execution",
                        step=step_num
                    )

                    print(chunk, end="", flush=True)

                print()

                step_results.append(step_result)

                yield StreamEvent.create(
                    StreamEventType.STEP_FINISH,
                    self.name,
                    phase="execution",
                    step=step_num,
                    result=step_result
                )

            yield StreamEvent.create(
                StreamEventType.STEP_START,
                self.name,
                phase="final_answer",
                description="生成最终答案"
            )

            final_prompt = f"""原始问题: {input_text}

执行计划和结果:
{chr(10).join([f"{i+1}. {plan[i]} -> {step_results[i]}" for i in range(len(plan))])}

请基于以上步骤的执行结果，给出原始问题的最终答案。"""

            final_messages = [{"role": "user", "content": final_prompt}]

            final_answer = ""
            async for chunk in self.llm.astream_invoke(final_messages, **execution_kwargs):
                final_answer += chunk

                yield StreamEvent.create(
                    StreamEventType.LLM_CHUNK,
                    self.name,
                    chunk=chunk,
                    phase="final_answer"
                )

            yield StreamEvent.create(
                StreamEventType.AGENT_FINISH,
                self.name,
                result=final_answer,
                total_steps=len(plan)
            )

            print(f"\n--- 任务完成 ---\n最终答案: {final_answer}")

            self.add_message(Message(input_text, "user"))
            self.add_message(Message(final_answer, "assistant"))

        except Exception as e:
            yield StreamEvent.create(
                StreamEventType.ERROR,
                self.name,
                error=str(e),
                error_type=type(e).__name__
            )
            raise


# 兼容更自然的类名写法，便于外部显式加载该文件后取用。
PlanSolveAgentV2 = PlanSolveAgent20
PlanAndSolveAgent20 = PlanSolveAgent20
