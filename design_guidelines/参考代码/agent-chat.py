"""HelloAgents 通用命令行测试器。

用法：
    python examples/agent-chat.py
    python examples/agent-chat.py --agent react --question "请介绍红楼梦"
"""

from argparse import ArgumentParser
from functools import wraps
from pathlib import Path
import sys
from threading import Event, Thread
import time
from typing import Any, Callable, Optional

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

from hello_agents import HelloAgentsLLM
from hello_agents.agents.factory import (
    create_agent,
    get_agent_descriptions,
    list_agent_types,
    normalize_agent_type,
)
from hello_agents.core.agent import Agent
from hello_agents.core.config import Config


EXIT_COMMANDS = {"exit", "quit", "q"}
BACK_COMMANDS = {"back", "menu", "返回"}


class Spinner:
    """在等待模型响应时显示一个轻量转动提示。"""

    def __init__(self, message: str = "等待模型响应中"):
        self.message = message
        self._stop_event = Event()
        self._thread: Optional[Thread] = None
        self._enabled = sys.stderr.isatty()

    def start(self) -> None:
        if not self._enabled:
            return

        self._stop_event.clear()
        self._thread = Thread(target=self._spin, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if not self._enabled:
            return

        self._stop_event.set()
        if self._thread:
            self._thread.join()
        sys.stderr.write("\r" + " " * (len(self.message) + 8) + "\r")
        sys.stderr.flush()

    def _spin(self) -> None:
        frames = "|/-\\"
        index = 0
        while not self._stop_event.is_set():
            sys.stderr.write(f"\r{self.message} {frames[index % len(frames)]}")
            sys.stderr.flush()
            index += 1
            time.sleep(0.12)


def enable_llm_spinner(llm: HelloAgentsLLM) -> HelloAgentsLLM:
    """只包装 CLI 使用的 LLM 调用，让等待 API 时有可见反馈。"""

    def wrap_call(method: Callable[..., Any], message: str) -> Callable[..., Any]:
        @wraps(method)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            spinner = Spinner(message)
            spinner.start()
            try:
                return method(*args, **kwargs)
            finally:
                spinner.stop()

        return wrapped

    llm.invoke = wrap_call(llm.invoke, "等待模型响应中")
    llm.invoke_with_tools = wrap_call(llm.invoke_with_tools, "等待模型工具调用响应中")
    return llm


def build_config() -> Config:
    """创建适合命令行冒烟测试的轻量配置。"""
    return Config(
        trace_enabled=False,
        session_enabled=False,
        skills_enabled=False,
        subagent_enabled=False,
        todowrite_enabled=False,
        devlog_enabled=False,
    )


def build_agent(agent_type: str, llm: HelloAgentsLLM) -> Agent:
    """按类型创建一个全新的 Agent，会话退出后直接丢弃。"""
    normalized_type = normalize_agent_type(agent_type)
    return create_agent(
        agent_type=normalized_type,
        name=f"{normalized_type}-chat",
        llm=llm,
        config=build_config(),
    )


def print_welcome() -> None:
    print("=" * 72)
    print("HelloAgents 通用 Agent 测试器")
    print("=" * 72)
    print("这个脚本用于本项目教程和开发过程中的本地冒烟测试。")
    print("先选择 Agent，再进入对应命令行会话；输入 back 返回菜单，输入 quit/exit/q 退出程序。")
    print("返回菜单后当前 Agent 会话会被清空，不保存历史。")


def choose_agent() -> Optional[str]:
    """展示 Agent 菜单，返回用户选择的 Agent 类型；返回 None 表示退出。"""
    descriptions = get_agent_descriptions()
    agent_types = list_agent_types()

    while True:
        print("\n请选择要测试的 Agent：")
        for index, agent_type in enumerate(agent_types, 1):
            print(f"  {index}. {agent_type:<10} {descriptions[agent_type]}")
        print(f"  {len(agent_types) + 1}. 退出程序")

        choice = input("\n输入编号或 agent 名称: ").strip()
        if not choice:
            continue

        if choice.lower() in EXIT_COMMANDS:
            return None

        if choice.isdigit():
            index = int(choice)
            if 1 <= index <= len(agent_types):
                return agent_types[index - 1]
            if index == len(agent_types) + 1:
                return None

        try:
            return normalize_agent_type(choice)
        except ValueError as exc:
            print(f"无效选择：{exc}")


def run_agent_session(agent_type: str, llm: HelloAgentsLLM) -> bool:
    """进入单个 Agent 的多轮会话；返回 False 表示退出程序。"""
    agent = build_agent(agent_type, llm)
    agent_type = normalize_agent_type(agent_type)

    print(f"\n已进入 {agent_type} 会话。")
    print("输入问题开始对话；输入 back 返回菜单并清空本会话；输入 quit/exit/q 退出程序。")

    while True:
        question = input(f"\n[{agent_type}] You: ").strip()
        if not question:
            continue

        lowered = question.lower()
        if lowered in EXIT_COMMANDS:
            return False
        if lowered in BACK_COMMANDS:
            print(f"已退出 {agent_type} 会话，历史已清空。")
            return True

        answer = agent.run(question)
        print(f"\n[{agent_type}] Assistant: {answer}")


def run_once(agent_type: str, question: str) -> None:
    """兼容原先的一次性测试模式。"""
    load_dotenv()
    llm = enable_llm_spinner(HelloAgentsLLM())
    agent = build_agent(agent_type, llm)
    normalized_type = normalize_agent_type(agent_type)

    answer = agent.run(question)
    print(f"\n[{normalized_type}] Assistant: {answer}")


def run_interactive(default_agent: Optional[str] = None) -> None:
    """启动常驻交互模式。"""
    load_dotenv()
    llm = enable_llm_spinner(HelloAgentsLLM())

    print_welcome()

    if default_agent:
        should_continue = run_agent_session(default_agent, llm)
        if not should_continue:
            print("Bye.")
            return

    while True:
        agent_type = choose_agent()
        if agent_type is None:
            print("Bye.")
            return

        should_continue = run_agent_session(agent_type, llm)
        if not should_continue:
            print("Bye.")
            return


def main() -> None:
    parser = ArgumentParser(description="HelloAgents 通用 Agent 命令行测试器。")
    parser.add_argument(
        "-a",
        "--agent",
        help="启动时选择的 Agent 类型，支持 simple/react/reflection/plan/plan2。",
    )
    parser.add_argument("-q", "--question", help="运行一次问题后退出。")
    args = parser.parse_args()

    agent_type = args.agent or "react"
    if args.question:
        run_once(agent_type, args.question)
        return

    run_interactive(default_agent=args.agent)


if __name__ == "__main__":
    main()
