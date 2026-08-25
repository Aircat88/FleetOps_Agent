import { describe, expect, it } from "vitest";

import { appendMemoryActivityCard, appendMemoryReviewCard, applyLiveFrame, ensureFinalAnswer, projectReplay } from "@/fleetops/projectThread";
import type { ReplayEntry } from "@/fleetops/types";

describe("FleetOps UIMessage projection", () => {
  it("adds the authoritative completion answer only when streaming did not show it", () => {
    const missing = ensureFinalAnswer([], "run-one", "Final answer", 1);
    expect(missing).toMatchObject([{ id: "completion-run-one", content: "Final answer" }]);
    expect(ensureFinalAnswer(missing, "run-one", "Final answer", 2)).toBe(missing);
  });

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

  it("updates one persisted memory review card through terminal states", () => {
    const queued = appendMemoryReviewCard([], {
      type: "activity", event: "memory_review", job_id: "review-1", status: "pending",
    });
    const completed = appendMemoryReviewCard(queued, {
      type: "activity", event: "memory_review", job_id: "review-1", status: "completed", candidate_count: 2,
    });

    expect(completed).toHaveLength(1);
    expect(completed[0].traces).toEqual(["Memory review - completed (2 candidates)"]);
  });

  it("keeps a proposed memory candidate out of the conversation timeline", () => {
    const messages = applyLiveFrame([], {
      type: "activity", event: "memory_candidate_proposed", session_id: "session-one",
      run_id: "run-one", sequence: 4, candidate_id: "candidate-1", title: "用户姓名", status: "pending",
    });

    expect(messages).toEqual([]);
  });

  it("rehydrates a durable candidate activity as a compact trace", () => {
    const messages = appendMemoryActivityCard([], {
      type: "activity", event: "memory_activity", activity_id: "activity-1", kind: "candidate_confirmed",
      candidate_id: "candidate-1", title: "用户姓名", status: "active", created_at: "2026-08-20T12:00:00Z",
      candidate: { candidate_id: "candidate-1", title: "用户姓名", status: "confirmed", content: "用户叫李瑞" },
    });

    expect(messages).toMatchObject([{
      id: "memory-activity-activity-1",
      kind: "trace",
      traces: ["Memory candidate_confirmed - 用户姓名 (active)"],
    }]);
  });

  it("replays a durable memory mutation once by activity identity", () => {
    const first = appendMemoryActivityCard([], {
      type: "activity", activity_id: "activity-1", kind: "candidate_confirmed",
      title: "Queue policy", status: "active", created_at: "2026-08-20T12:00:00Z",
    });
    const repeated = appendMemoryActivityCard(first, {
      type: "activity", activity_id: "activity-1", kind: "candidate_confirmed",
      title: "Queue policy", status: "active", created_at: "2026-08-20T12:00:00Z",
    });

    expect(repeated).toHaveLength(1);
    expect(repeated[0].traces).toEqual(["Memory candidate_confirmed - Queue policy (active)"]);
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
