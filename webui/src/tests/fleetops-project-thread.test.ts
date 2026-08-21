import { describe, expect, it } from "vitest";

import { applyLiveFrame, projectReplay } from "@/fleetops/projectThread";
import type { ReplayEntry } from "@/fleetops/types";

describe("FleetOps UIMessage projection", () => {
  it("projects replay in canonical sequence with tools in the same timeline", () => {
    const entries: ReplayEntry[] = [
      replay({ entry_id: "answer", sequence: 3, kind: "assistant", content: "done" }),
      replay({ entry_id: "user", sequence: 1, kind: "user", content: "inspect" }),
      replay({
        entry_id: "tool", sequence: 2, kind: "tool", content: null,
        tool_name: "shell", tool_status: "interrupted",
      }),
    ];

    const messages = projectReplay(entries);
    expect(messages.map((item) => item.id)).toEqual(["user", "tool", "answer"]);
    expect(messages[1]).toMatchObject({
      role: "assistant", kind: "trace", traces: ["shell - interrupted"],
      toolEvents: [{ call_id: "tool", name: "shell", phase: "error" }],
    });
  });

  it("reconciles pending and terminal tool frames by run and call id", () => {
    const pending = applyLiveFrame([], {
      type: "activity", event: "tool_input_status", session_id: "session-one",
      run_id: "run-one", sequence: 2, call_id: "call-one", tool_name: "shell", status: "collecting",
    });
    const terminal = applyLiveFrame(pending, {
      type: "activity", event: "capability_completed", session_id: "session-one",
      run_id: "run-one", sequence: 5, call_id: "call-one", capability_name: "shell", status: "unknown",
    });

    expect(terminal).toHaveLength(1);
    expect(terminal[0]).toMatchObject({
      id: "activity-run-one-call-one",
      traces: ["shell - unknown"],
      isStreaming: false,
      toolEvents: [{ call_id: "call-one", name: "shell", phase: "error" }],
    });
  });

  it("does not materialize repeated model-start progress rows", () => {
    const first = applyLiveFrame([], {
      type: "activity", event: "progress_updated", stage: "model",
      session_id: "session-one", run_id: "run-one", sequence: 2,
      message: "正在调用模型",
    });
    const second = applyLiveFrame(first, {
      type: "activity", event: "progress_updated", stage: "model",
      session_id: "session-one", run_id: "run-one", sequence: 8,
      message: "正在调用模型",
    });
    expect(second).toEqual([]);
  });

  it("merges provider-exposed reasoning into one reasoning block", () => {
    const first = applyLiveFrame([], {
      type: "activity", event: "reasoning_delta", block_id: "reasoning-0",
      session_id: "session-one", run_id: "run-one", sequence: 2, text: "检查",
    });
    const second = applyLiveFrame(first, {
      type: "activity", event: "reasoning_delta", block_id: "reasoning-0",
      session_id: "session-one", run_id: "run-one", sequence: 3, text: "状态",
    });
    expect(second).toHaveLength(1);
    expect(second[0]).toMatchObject({ reasoning: "检查状态", reasoningStreaming: true });
  });
});

function replay(overrides: Partial<ReplayEntry>): ReplayEntry {
  return {
    entry_id: "entry", sequence: 1, run_id: "run-one", kind: "assistant",
    content: null, tool_name: null, tool_status: null, tool_summary: null,
    created_at: "2026-08-20T12:00:00Z", ...overrides,
  };
}
