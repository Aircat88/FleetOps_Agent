"""Render the Phase 2.5 FleetOps technical flow as a review artifact."""

from __future__ import annotations

from math import atan2, cos, pi, sin
from pathlib import Path
import textwrap

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "fleetops_phase2_5_technical_flow.png"
FONT_PATH = Path(r"C:\Windows\Fonts\simhei.ttf")

WIDTH = 3000
HEIGHT = 2100

COLORS = {
    "ink": "#172033",
    "muted": "#5E6B7F",
    "line": "#718096",
    "blue": "#2F6FED",
    "blue_fill": "#EAF1FF",
    "green": "#247A52",
    "green_fill": "#EAF8F0",
    "amber": "#B56A00",
    "amber_fill": "#FFF4D8",
    "gray": "#7A8494",
    "gray_fill": "#F3F5F8",
    "red": "#B4473A",
    "red_fill": "#FFF0ED",
    "white": "#FFFFFF",
    "panel": "#F8FAFC",
}


def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_PATH), size=size)


TITLE = font(58)
SUBTITLE = font(29)
BOX_TITLE = font(31)
BOX_TEXT = font(23)
SMALL = font(20)
TAG = font(19)


def text_size(draw: ImageDraw.ImageDraw, value: str, use_font: ImageFont.FreeTypeFont):
    box = draw.textbbox((0, 0), value, font=use_font)
    return box[2] - box[0], box[3] - box[1]


def wrap(draw: ImageDraw.ImageDraw, value: str, use_font, max_width: int):
    lines: list[str] = []
    for paragraph in value.split("\n"):
        if not paragraph:
            lines.append("")
            continue
        current = ""
        for char in paragraph:
            candidate = current + char
            if current and text_size(draw, candidate, use_font)[0] > max_width:
                lines.append(current)
                current = char
            else:
                current = candidate
        if current:
            lines.append(current)
    return lines


def dashed_round_rect(draw, box, radius, fill, outline, width=4, dash=14):
    draw.rounded_rectangle(box, radius=radius, fill=fill)
    x1, y1, x2, y2 = box
    for x in range(x1 + radius, x2 - radius, dash * 2):
        draw.line((x, y1, min(x + dash, x2 - radius), y1), fill=outline, width=width)
        draw.line((x, y2, min(x + dash, x2 - radius), y2), fill=outline, width=width)
    for y in range(y1 + radius, y2 - radius, dash * 2):
        draw.line((x1, y, x1, min(y + dash, y2 - radius)), fill=outline, width=width)
        draw.line((x2, y, x2, min(y + dash, y2 - radius)), fill=outline, width=width)


def card(
    draw,
    box,
    title,
    body="",
    *,
    color="blue",
    status="",
    dashed=False,
    title_size=None,
):
    x1, y1, x2, y2 = box
    outline = COLORS[color]
    fill = COLORS[f"{color}_fill"]
    if dashed:
        dashed_round_rect(draw, box, 24, fill, outline)
    else:
        draw.rounded_rectangle(box, radius=24, fill=fill, outline=outline, width=4)
    if status:
        tag_w = text_size(draw, status, TAG)[0] + 28
        draw.rounded_rectangle(
            (x2 - tag_w - 15, y1 + 13, x2 - 15, y1 + 47),
            radius=15,
            fill=outline,
        )
        draw.text((x2 - tag_w - 1, y1 + 20), status, font=TAG, fill=COLORS["white"])
    use_title = title_size or BOX_TITLE
    title_lines = wrap(draw, title, use_title, x2 - x1 - 40)
    ty = y1 + 23
    for line in title_lines:
        draw.text((x1 + 22, ty), line, font=use_title, fill=COLORS["ink"])
        ty += use_title.size + 8
    if body:
        ty += 5
        for line in wrap(draw, body, BOX_TEXT, x2 - x1 - 40):
            draw.text((x1 + 22, ty), line, font=BOX_TEXT, fill=COLORS["muted"])
            ty += BOX_TEXT.size + 7


def arrow(draw, points, *, color=None, width=5, label=None, label_xy=None, dashed=False):
    color = color or COLORS["line"]
    if dashed:
        for a, b in zip(points, points[1:]):
            x1, y1 = a
            x2, y2 = b
            length = max(abs(x2 - x1), abs(y2 - y1))
            steps = max(1, int(length / 24))
            for i in range(0, steps, 2):
                t1 = i / steps
                t2 = min(1, (i + 1) / steps)
                draw.line(
                    (x1 + (x2 - x1) * t1, y1 + (y2 - y1) * t1,
                     x1 + (x2 - x1) * t2, y1 + (y2 - y1) * t2),
                    fill=color,
                    width=width,
                )
    else:
        draw.line(points, fill=color, width=width, joint="curve")
    (x1, y1), (x2, y2) = points[-2], points[-1]
    angle = atan2(y2 - y1, x2 - x1)
    size = 18
    p1 = (x2 - size * cos(angle - pi / 6), y2 - size * sin(angle - pi / 6))
    p2 = (x2 - size * cos(angle + pi / 6), y2 - size * sin(angle + pi / 6))
    draw.polygon(((x2, y2), p1, p2), fill=color)
    if label and label_xy:
        draw.rounded_rectangle(
            (label_xy[0] - 8, label_xy[1] - 5, label_xy[0] + text_size(draw, label, SMALL)[0] + 8, label_xy[1] + 27),
            radius=8,
            fill=COLORS["white"],
        )
        draw.text(label_xy, label, font=SMALL, fill=color)


def main() -> None:
    image = Image.new("RGB", (WIDTH, HEIGHT), COLORS["white"])
    draw = ImageDraw.Draw(image)

    draw.text((80, 45), "FleetOps Phase 2.5 技术实现流程", font=TITLE, fill=COLORS["ink"])
    draw.text(
        (82, 120),
        "开发者视角 · Phase 3 之前 · 模型生成结构化 argv / Tool 治理执行 / 单一主循环",
        font=SUBTITLE,
        fill=COLORS["muted"],
    )

    # Legend
    legend_x = 2200
    for idx, (label, color, dashed) in enumerate(
        (("已实现", "blue", False), ("当前硬化", "amber", False), ("后续阶段", "gray", True))
    ):
        x = legend_x + idx * 245
        box = (x, 70, x + 42, 108)
        if dashed:
            dashed_round_rect(draw, box, 8, COLORS[f"{color}_fill"], COLORS[color], width=3, dash=7)
        else:
            draw.rounded_rectangle(box, radius=8, fill=COLORS[f"{color}_fill"], outline=COLORS[color], width=3)
        draw.text((x + 55, 76), label, font=SMALL, fill=COLORS["ink"])

    # Entry and reasoning loop
    card(draw, (80, 250, 420, 400), "用户问题", "当前入口：CLI ask / chat", status="已实现")
    card(
        draw,
        (500, 230, 940, 420),
        "FleetOpsSessionService",
        "session_id · revision/CAS · actor/environment · 运行快照 · 内存 State",
        color="green",
        status="Phase 2.5",
    )
    card(
        draw,
        (1030, 220, 1530, 430),
        "ReasonNode + LLM",
        "System Prompt + State.messages + Provider 原生 Tool Calling\n合法路由由 WorkflowDefinition 固定",
        status="核心循环",
    )
    arrow(draw, [(420, 325), (500, 325)], color=COLORS["blue"])
    arrow(draw, [(940, 325), (1030, 325)], color=COLORS["blue"])

    card(draw, (120, 560, 470, 700), "直接回答", "无 Tool Call 且返回文本", color="green", status="已实现")
    card(draw, (600, 550, 1010, 720), "请求用户补充", "fleetops_request_user_input\n结构化 UserInputRequest", color="green", status="已实现")
    card(draw, (1160, 550, 1570, 720), "选择额外能力", "LLM 读取 Tool Description/Schema\n生成 ToolCall 与结构化参数", status="已实现")

    arrow(draw, [(1160, 430), (295, 500), (295, 560)], label="final_answer", label_xy=(480, 454))
    arrow(draw, [(1250, 430), (805, 500), (805, 550)], label="request_user_input", label_xy=(820, 454))
    arrow(draw, [(1360, 430), (1365, 550)], label="capability_calls", label_xy=(1380, 475))

    card(draw, (120, 790, 470, 925), "RespondNode", "FleetOpsResponse → CLI 输出", color="green", status="已实现")
    arrow(draw, [(295, 700), (295, 790)], color=COLORS["green"])

    card(draw, (600, 790, 1010, 945), "AwaitUserInputNode", "Run 结束；Session = awaiting_user_input", color="green", status="已实现")
    card(draw, (600, 1015, 1010, 1175), "submit_message", "新 RunContext；用户输入先写入旧 State，再回到 Reason", color="green", status="已实现")
    arrow(draw, [(805, 720), (805, 790)], color=COLORS["green"])
    arrow(draw, [(805, 945), (805, 1015)], color=COLORS["green"])
    arrow(draw, [(600, 1095), (530, 1095), (530, 470), (1120, 470), (1120, 430)], color=COLORS["green"], label="continue_turn", label_xy=(540, 1030))

    # Capability families
    card(draw, (1100, 790, 1470, 950), "事实观察", "Inventory + 动态 argv + Linux/SSH\n11 个只读 Capability", status="已实现")
    card(draw, (1540, 790, 1910, 950), "知识与记忆", "RAG · Runbook · 历史事件", color="gray", status="MVP 后", dashed=True)
    card(draw, (1980, 790, 2350, 950), "行动执行", "ActionPlan · 审批 · canary\n执行 · 恢复验证", color="gray", status="Phase 3", dashed=True)
    arrow(draw, [(1365, 720), (1285, 790)], color=COLORS["blue"])
    arrow(draw, [(1410, 720), (1725, 790)], color=COLORS["gray"], dashed=True)
    arrow(draw, [(1460, 720), (2165, 790)], color=COLORS["gray"], dashed=True)

    # Governance panel
    panel = (1080, 1040, 2900, 1665)
    draw.rounded_rectangle(panel, radius=30, fill=COLORS["panel"], outline="#CBD5E1", width=4)
    draw.text((1120, 1070), "统一 ToolGateway 治理与执行管线", font=BOX_TITLE, fill=COLORS["ink"])
    draw.text((1650, 1075), "任何已注册外部 Capability 都必须经过；失败默认受控返回 / 关键审计失败则 fail-closed", font=SMALL, fill=COLORS["muted"])

    gov_boxes = [
        ((1130, 1150, 1510, 1295), "① 可见性 + Catalog", "RunSpec.tool_names\n静态 ToolDefinition"),
        ((1580, 1150, 1960, 1295), "② Schema + 命令策略", "JSON/Pydantic + argv\n高危命令二次拦截"),
        ((2030, 1150, 2410, 1295), "③ 目标解析", "InventoryTargetResolver\n稳定、唯一、允许的目标"),
        ((2480, 1150, 2860, 1295), "④ 强制审计", "PROPOSED；失败不执行"),
        ((1130, 1400, 1510, 1545), "⑤ Policy", "当前 ReadOnlyPolicy\n写操作一律拒绝"),
        ((1580, 1400, 1960, 1545), "⑥ ToolExecutor", "Tool/AsyncSSH 执行 argv\n超时 · 取消 · 并发上限"),
        ((2030, 1400, 2410, 1545), "⑦ 结果防线", "输出 Schema · 脱敏\npartial/failed/denied"),
        ((2480, 1400, 2860, 1545), "⑧ Evidence + Audit", "完整脱敏结果落盘\n返回引用与受控摘要"),
    ]
    for box, heading, body in gov_boxes:
        card(draw, box, heading, body, title_size=font(26), status="已实现")
    arrow(draw, [(1285, 950), (1285, 1040)], color=COLORS["blue"])
    arrow(draw, [(1725, 950), (1725, 1040)], color=COLORS["gray"], dashed=True)
    arrow(draw, [(2165, 950), (2165, 1040)], color=COLORS["gray"], dashed=True)
    arrow(draw, [(1510, 1222), (1580, 1222)])
    arrow(draw, [(1960, 1222), (2030, 1222)])
    arrow(draw, [(2410, 1222), (2480, 1222)])
    arrow(draw, [(2670, 1295), (2670, 1350), (1320, 1350), (1320, 1400)])
    arrow(draw, [(1510, 1472), (1580, 1472)])
    arrow(draw, [(1960, 1472), (2030, 1472)])
    arrow(draw, [(2410, 1472), (2480, 1472)])

    # Return to State / Context / Reason
    card(draw, (1080, 1740, 1570, 1900), "更新 FleetOpsAgentState", "assistant ToolCall + role=tool Result\nargv · 回执 · observations · evidence_refs", color="green", status="已实现")
    card(draw, (1660, 1740, 2150, 1900), "Context 投影", "单结果限额；超限仍是合法 JSON 信封\n全会话 ContextSelector 尚未接线", color="amber", status="部分")
    card(draw, (2240, 1740, 2900, 1900), "RunContext 横切治理", "step / LLM / Tool / wall / token 预算 · cancellation\nRuntimeEvent · RunAudit · session_id→run_id", color="amber", status="已实现+硬化")
    arrow(draw, [(2670, 1545), (2670, 1685), (1325, 1685), (1325, 1740)], color=COLORS["green"])
    arrow(draw, [(1570, 1820), (1660, 1820)], color=COLORS["green"])
    arrow(draw, [(1905, 1740), (1905, 1685), (1590, 1685), (1590, 480), (1450, 480), (1450, 430)], color=COLORS["green"], label="ToolResult → Reason", label_xy=(1605, 1615))

    draw.rounded_rectangle((80, 1970, 2900, 2050), radius=18, fill=COLORS["amber_fill"], outline=COLORS["amber"], width=3)
    draw.text((110, 1994), "方向纠偏：固定语义 Tool 仅作快捷能力；模型保留结构化命令规划自由，Tool 负责高危拦截、SSH 执行、审计和回执。", font=BOX_TEXT, fill=COLORS["ink"])

    image.save(OUTPUT, format="PNG", optimize=True)
    print(OUTPUT)


if __name__ == "__main__":
    main()
